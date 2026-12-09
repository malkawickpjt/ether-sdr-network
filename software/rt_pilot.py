"""(v36) Real-time test of the pilot SNR: the real hub.py / file_whatsappRING3.py code (chat_ui + RadioLink
threads, the pilot estimator's ZMQ socket on every station) against radio_emulator.py, whose flowgraphs publish a
pilot record for every frame a station receives, with the SNR of the channel's margin model.

Node B's link carries 96 kS/s but not 192 kS/s (SNR about 9 dB at 96k, about 6 dB expected at 192k, where frames
of 576 bits are lost more often than not).  With --pilot the network climbs to 96k and never tries 192k; every
station shows the SNR of its links; B reports its downlink SNR to the hub in its END frames.  Rate decisions are
made faster than on the real network (shorter windows), so the test takes about 3 minutes.

    python rt_pilot.py                (RT_REAL=1: with the real PyQt5 / pyzmq, as on the lab PCs)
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
import rt_compat as C                 # stand-ins for PyQt5/pyzmq, or the real ones with RT_REAL=1

from rt_compat import process_events
import sdr_link as L
import radio_emulator as RE
import hub as HUBAPP
import file_whatsappRING3 as NODEAPP
import chat_ui

# faster decisions than on the real network
L.RATE_UP_WIN_S, L.RATE_HOLD_S, L.RATE_EVAL_S, L.RATE_UP_MIN_FRAMES = 25.0, 10.0, 5.0, 20
MODES = [L.parse_mode(x, 1) for x in ('48000', '96000', '192000')]
RESTART_S = 2.5

phy = L.PhyParams(samp_rate=48000)
ports = {'E': (5555, 5556, 5557, 5558), 'A': (6555, 6556, 6557, 6558), 'B': (7555, 7556, 7557, 7558)}
emu = RE.Emulator([(n, L.HUB_ID if n == 'E' else L.NODE_MAP[n], "tcp://127.0.0.1:%d" % p[0],
                    "tcp://127.0.0.1:%d" % p[1]) for n, p in ports.items()], loss=0.002, phy=phy, seed=7,
                  pilot={n: "tcp://127.0.0.1:%d" % p[3] for n, p in ports.items()})
emu.ch.margins = {'A': 25.0, 'B': 9.0}
for port in emu.ports:
    port.start_heartbeat(emu.ctx, emu.zmq, "tcp://127.0.0.1:%d" % ports[port.name][2])
emu.start()
RECV = {}


def args_for(n):
    p = L.add_link_args(argparse.ArgumentParser())
    tx, rx, lv, pi = ports[n]
    return p.parse_args(['--tx', 'tcp://127.0.0.1:%d' % tx, '--rx', 'tcp://127.0.0.1:%d' % rx,
                         '--levels', 'tcp://127.0.0.1:%d' % lv, '--watch-levels', '--samp-rate', '48000',
                         '--adaptive-rate', '--rates', ",".join(L.mode_arg(m) for m in MODES),
                         '--pilot', '--pilot-addr', 'tcp://127.0.0.1:%d' % pi])


_orig_dir = chat_ui.received_dir
chat_ui.received_dir = lambda: getattr(chat_ui, '_cur_recv', None) or _orig_dir()


def make(n):
    RECV[n] = tempfile.mkdtemp(prefix="recv_%s_" % n)
    w = HUBAPP.HubParticipant(args_for('E')) if n == 'E' else NODEAPP.PeripheralNode(n, args_for(n))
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
sent = []
rng = random.Random(3)
k = 0
t0 = time.time()
reached = None
while time.time() - t0 < 240:
    a = rng.choice('EAB')
    b = rng.choice([x for x in 'EAB' if x != a])
    txt = "msg %d" % k
    k += 1
    say(a, 'E (Hub)' if b == 'E' and a != 'E' else b, txt)
    sent.append((a, b, txt))
    wait_for(lambda: False, 4.0)
    if reached is None and all_at((96000, 1)):
        reached = time.time()
    if reached is not None and time.time() - reached > 90:
        break
check(reached is not None, "the network went up to 96 kS/s (after %.0f s)" % ((reached or time.time()) - t0))
tried = [l for l in hubw.chat_display.lines if "[Rate] Trying 192 kS/s" in l]
check(not tried, "192 kS/s was not tried in the %.0f s at 96 kS/s" % (time.time() - (reached or time.time())))
hold = [re.sub(r"<[^>]+>", "", l) for l in hubw.chat_display.lines if "predicted SNR" in l]
check(bool(hold), "the hub's window says why: %s" % (hold[-1][hold[-1].find("predicted"):][:170] if hold else "-"))
check(all_at((96000, 1)), "everyone at 96 kS/s")
st_e, st_a, st_b = C.label(hubw.status_label), C.label(aw.status_label), C.label(bw.status_label)
m = re.search(r"SNR up/down: ([^|]*)", st_e)
check(m is not None and re.search(r"A \d+/\d+", m.group(1)) and re.search(r"B \d+/\d+", m.group(1)),
      "hub status line: %s" % (m.group(0).strip() if m else st_e[:120]))
mb = re.search(r"SNR from the hub (\d+) dB", st_b)
check(mb is not None and 6 <= int(mb.group(1)) <= 12, "B's status line: %s" % (mb.group(0) if mb else st_b[:120]))
ma = re.search(r"SNR from the hub (\d+) dB", st_a)
check(ma is not None and int(ma.group(1)) >= 16, "A's status line: %s" % (ma.group(0) if ma else st_a[:120]))
t = hubw.link.clock()
up, dl = hubw.engine.pilot_link(L.NODE_MAP['B'], t)
check(up is not None and dl is not None, "the hub has B's uplink SNR (%s) and B's report of its downlink (%s)"
      % (L.PilotStats.text(up, True) if up else "-", "-" if dl is None else "%.1f dB" % dl[0]))
check(all(has(w, r"\[Pilot\] Measuring the SNR") for w in wins.values()), "[Pilot] line in every window")


def delivered(a, b, txt):
    w = wins[b]
    return has(w, r"\[%s\]:</b> %s$" % (re.escape("E (Hub)" if a == 'E' else a), re.escape(txt)))


ok = wait_for(lambda: all(delivered(*x) for x in sent), 120)
miss = [x for x in sent if not delivered(*x)]
check(ok, "%d/%d chat messages delivered%s" % (len(sent) - len(miss), len(sent), (" missing %s" % miss[:5]) if miss else ""))
bad = [(n, l) for n, w in wins.items() for l in w.chat_display.lines
       if 'Internal' in l or 'stopped delivering' in l or 'No data from the flowgraph' in l or 'No SNR readings' in l]
check(not bad, "no internal errors / flowgraph / pilot alarms in any window%s" % (" %s" % bad[:3] if bad else ""))
offline = [l for l in hubw.chat_display.lines if 'is offline' in l]
check(not offline, "nobody went offline (%d)" % len(offline))
for n, w in wins.items():
    print("  %s requests: %s" % (n, ", ".join("%.0fs:%s" % (t_ - t0, L.mode_text(r)) for t_, r in w._requests)))
print("  status E:", st_e[:200])
print("  status B:", st_b[:160])
print("emulator:", emu.stats(), "pilot records:", dict(emu.ch.st_pilot))
print("\nRESULT:", "FAILED %s" % fails if fails else "ALL PASSED")
os._exit(1 if fails else 0)
