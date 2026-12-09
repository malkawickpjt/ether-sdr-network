"""(v35) Real-time test of the automatic hub choice: the real hub.py / file_whatsappRING3.py windows (chat_ui +
RadioLink threads: listening turns swap the engine and retune the flowgraph through the real XML-RPC client
FlowgraphControl, role moves restart the flowgraph) with --failover --auto-hub, against radio_emulator.py, which gives
every station its own flowgraph control (gain + frequency, XML-RPC) and level output, and puts the stations in a line:

    E ---- 5 m ---- A ---- 5 m ---- B          (E's weakest link, to B, is 9 dB weaker than A's)

In-process fakes for pyzmq and PyQt5 (RT_REAL=1: the real libraries).  Takes about 6 minutes.

    python rt_autohub.py

What it does (docs/AUTOHUB.md):
  1. E (--auto-gain), A, B start with --failover --auto-hub and adaptive rate 48k/96k/192k: E becomes the hub;
     B cannot follow E at 192k (E-B too weak), so E's network stays at 96k.
  2. 'Choose best hub now' on E: A and B take a listening turn each (their flowgraph is retuned: RX to the uplink,
     TX parked; then back), E measures, decides: the network steps down to 48k and the hub role moves to A.
     E stays in the network as a member.
  3. Chat in every direction (E <-> A, E <-> B through A, broadcasts).
  4. 'Take the hub role back' on E: E runs the network again (at the lowest mode, so B can follow).
(This test shortens the gap between two listening turns to 8 s; everything else is as on the PCs.)
"""
import argparse
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rt_compat as C                 # stand-ins for PyQt5/pyzmq, or the real ones with RT_REAL=1
os.environ['SDR_LAUNCHER'] = '1'         # this test does what run_station.py does for a ROLE-SWITCH

from rt_compat import process_events
import sdr_link as L
import radio_emulator as RE
import hub as HUBAPP
import file_whatsappRING3 as NODEAPP
import chat_ui

L.AH_TURN_GAP_S = 8.0                # (test only: 20 s on the PCs)
RESTART_S = 2.5                      # how long a flowgraph restart takes in the emulator
RATES = "48000,96000,192000"
phy = L.PhyParams(samp_rate=48000)
ports = {'E': (5555, 5556, 5557, 18080), 'A': (6555, 6556, 6557, 18081), 'B': (7555, 7556, 7557, 18082)}
GEO = {'E': (0.0, 0.0), 'A': (5.0, 0.0), 'B': (10.0, 0.0)}
emu = RE.Emulator([(n, L.HUB_ID if n == 'E' else L.NODE_MAP[n], "tcp://127.0.0.1:%d" % p[0],
                    "tcp://127.0.0.1:%d" % p[1]) for n, p in ports.items()], loss=0.005, phy=phy, seed=13,
                  geometry=GEO, controls={n: (p[3], "tcp://127.0.0.1:%d" % p[2]) for n, p in ports.items()},
                  start_gain=50)
PORT = {p.name: p for p in emu.ports}
CTL = emu.controls
STATE = {n: tempfile.mkdtemp(prefix="ah_state_%s_" % n) for n in ports}
emu.start()
RECV = {}
ROLE_LOG = []
RATE_LOG = []


def args_for(n):
    p = L.add_link_args(argparse.ArgumentParser())
    tx, rx, lv, ctl = ports[n]
    a = ['--tx', 'tcp://127.0.0.1:%d' % tx, '--rx', 'tcp://127.0.0.1:%d' % rx, '--levels', 'tcp://127.0.0.1:%d' % lv,
         '--ctl', 'http://127.0.0.1:%d' % ctl, '--watch-levels', '--samp-rate', '48000', '--adaptive-rate',
         '--rates', RATES, '--failover', '--auto-hub', '--state-dir', STATE[n]]
    a += ['--auto-gain', '--start-role', 'hub'] if n == 'E' else ['--hub-auto-gain']
    return p.parse_args(a)


_orig_dir = chat_ui.received_dir
chat_ui.received_dir = lambda: getattr(chat_ui, '_cur_recv', None) or _orig_dir()


def make(n):
    RECV[n] = tempfile.mkdtemp(prefix="recv_%s_" % n)
    w = HUBAPP.HubParticipant(args_for('E')) if n == 'E' else NODEAPP.PeripheralNode(n, args_for(n))
    w._recv = RECV[n]
    port = PORT[n]

    def announce_role(role, mode, _port=port, _n=n):   # instead of the console line run_station.py reads
        ROLE_LOG.append((time.time(), _n, role, L.as_mode(mode)))
        _port.switch_role(role, mode, RESTART_S)

    def announce_rate(rate, _port=port, _n=n):
        RATE_LOG.append((time.time(), _n, L.as_mode(rate)))
        _port.switch(rate, RESTART_S)
    w.link.announce_role = announce_role
    w.link.announce_rate = announce_rate
    return w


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


def say(w, dst, text):
    w.dest_combo.setCurrentText(dst)
    w.text_input.setText(text)
    w.send_text()


def got(w, src_label, text):
    return has(w, r"\[%s\]:</b> %s$" % (re.escape(src_label), re.escape(text)))


def got_bc(w, src_label, text):
    return has(w, r"\[%s\] \(broadcast\):</b> %s$" % (re.escape(src_label), re.escape(text)))


def ready(holder_win, members, e_member=None):
    """holder runs the hub role on air, every member follows it and is authenticated (E as a MemberEngine)"""
    e = holder_win.engine
    if not (e.is_hub and e.switching is None):
        return False
    hid = e.holder
    for m in members + ([e_member] if e_member is not None else []):
        me = m.engine
        if me.is_hub or me.fol is None or me.fol['holder'] != hid or me.hub_key is None or me.auth_state is not None:
            return False
    if e_member is not None and not isinstance(e_member.engine, L.MemberEngine):
        return False
    return True


wins = {'E': make('E'), 'A': make('A'), 'B': make('B')}


class _StationLog(logging.Handler):
    """RT_LOG=<file>: every protocol log line with the station whose engine thread wrote it (debugging this test)"""

    def __init__(self, path):
        super().__init__(logging.INFO)
        self.f = open(path, "w", encoding="utf-8")
        self.t0 = time.time()

    def emit(self, r):
        who = "?"
        for n, w in list(wins.items()):
            link = getattr(w, 'link', None)
            if link is not None and threading.get_ident() in (getattr(link.eng_thread, 'ident', None),
                                                               getattr(getattr(link, 'rx_thread', None), 'ident', None)):
                who = n
        self.f.write("%7.1f %-2s %s\n" % (time.time() - self.t0, who, r.getMessage()[:400]))
        self.f.flush()


class _Lines(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.lines = []

    def emit(self, r):
        m = r.getMessage()
        if 'AUTOHUB' in m or 'SNIFF' in m or 'ENGINE ' in m or r.levelno >= logging.ERROR:
            self.lines.append((time.time(), m))


LINES = _Lines()
logging.getLogger("sdr_link").addHandler(LINES)
logging.getLogger("sdr_link").setLevel(logging.INFO)
if os.environ.get('RT_LOG'):
    logging.getLogger("sdr_link").addHandler(_StationLog(os.environ['RT_LOG']))


def logged(word):
    return [m for _t, m in LINES.lines if word in m]


E, A, B = wins['E'], wins['A'], wins['B']
t0 = time.time()

# 1 -------------------------------------------------------------------------------------------------- start
check(wait_for(lambda: ready(E, [A, B]), 90), "1. hub E runs the network, A and B authenticated (%.0f s)"
      % (time.time() - t0))
check(wait_for(lambda: sum(1 for l in E.chat_display.lines if 'Automatic receive gain is ON' in l) >= 1, 60),
      "1. E: automatic receive gain ON")
check(C.visible(E.autohub_btn) and not C.visible(A.autohub_btn) and not C.visible(B.autohub_btn),
      "1. 'Choose best hub now' on E only")
say(A, 'B', 'hello B')
say(B, 'E (Hub)', 'hello E')
check(wait_for(lambda: got(B, 'A', 'hello B') and got(E, 'B', 'hello E'), 60), "1. chat A->B and B->E")
for n in 'AB':
    check(CTL[n].mode == 'fast_attack' and CTL[n].rx_freq == float(RE.N.DL_HZ),
          "1. %s's flowgraph: RX %.1f GHz, gain mode %s (its own)" % (n, CTL[n].rx_freq / 1e9, CTL[n].mode))

# 2 -------------------------------------------------------------------------------------------------- choose now
check(wait_for(lambda: E.engine.cur_mode() == (96000, 1) and E.engine.switching is None, 150),
      "1. E's network climbed to 96k (192k needs a better E-B link than this geometry has)")
process_events(5.0)
E.autohub_btn.clicked.emit()             # the button, as a click (real Qt and the stand-in)
t = time.time()
check(wait_for(lambda: has(E, r"\[Auto hub\] Measuring the links now"), 10), "2. E: 'Measuring the links now'")
ok = wait_for(lambda: len(logged('SNIFF turn over')) >= 2, 300)
turns = logged('SNIFF turn over')
check(ok, "2. two listening turns (%.0f s): %s" % (time.time() - t, " | ".join(m[m.find('after'):][:80] for m in turns)))
check(not logged('settings not confirmed') and not logged('FLOWGRAPH-STALLED'),
      "2. every turn put the flowgraph's own settings back (confirmed through XML-RPC)")
for n in 'AB':
    c = CTL[n]
    check(c.calls['set_rx_freq'] >= 2 and c.calls['set_tx_freq'] >= 2,
          "2. %s's flowgraph was retuned and back through XML-RPC (set_rx_freq x%d, set_tx_freq x%d, set_rx_gain x%d)"
          % (n, c.calls['set_rx_freq'], c.calls['set_tx_freq'], c.calls['set_rx_gain']))
ok = wait_for(lambda: logged('AUTOHUB decision'), 120)
dec = logged('AUTOHUB decision')
check(ok and 'moves from E to A' in dec[0], "2. decision: %s" % (dec[0][:170] if dec else "none"))
for m in logged('AUTOHUB links') + logged('AUTOHUB scores'):
    print("   " + m[:260])
check(wait_for(lambda: ready(A, [B], e_member=E), 180), "2. A runs the network, B follows it, E is a member (%.0f s)"
      % (time.time() - t))
process_events(0.5)
check(C.title(A).endswith("ACTING HUB") and "member" in C.title(E), "2. titles: '%s' / '%s'" % (C.title(A), C.title(E)))
check(C.text(E.role_btn) == "Take the hub role back" and C.visible(E.role_btn), "2. E shows 'Take the hub role back'")
check(C.visible(A.autohub_btn) and not C.visible(E.autohub_btn), "2. 'Choose best hub now' moved to A's window")
check(has(E, r"\[Auto hub\] Links measured .*moves to Node A"), "2. E's window said why the role moves")
check(CTL['A'].rx_freq == float(RE.N.UL_HZ) and CTL['E'].rx_freq == float(RE.N.DL_HZ) and
      CTL['B'].rx_freq == float(RE.N.DL_HZ), "2. frequencies now: A RX %.1f GHz (hub), E RX %.1f, B RX %.1f GHz"
      % (CTL['A'].rx_freq / 1e9, CTL['E'].rx_freq / 1e9, CTL['B'].rx_freq / 1e9))
check(CTL['B'].mode == 'fast_attack' and CTL['E'].mode == 'fast_attack',
      "2. B and E (member) receive with their flowgraph's own gain mode (B %s, E %s)" % (CTL['B'].mode, CTL['E'].mode))
check(any(m == 'A' and mode == (48000, 1) for (_t, m, role, mode) in ROLE_LOG if role == 'hub'),
      "2. the role moved at the lowest mode (role switches: %s)" % ", ".join(
          "%s->%s %s" % (m, role, L.mode_text(mode)) for (_t, m, role, mode) in ROLE_LOG))
check(any(n == 'E' and mode == (48000, 1) and tt > t for (tt, n, mode) in RATE_LOG),
      "2. ... after the network stepped down from 96k (rate switches of E: %s)" % ", ".join(
          "%.0f s %s" % (tt - t0, L.mode_text(mode)) for (tt, n, mode) in RATE_LOG if n == 'E'))

# 3 -------------------------------------------------------------------------------------------------- chat
say(E, 'B', 'E to B via A')
say(B, 'E (Hub)', 'B to E via A')
say(E, 'A', 'E to the acting hub')
say(A, 'E (Hub)', 'acting hub to E')
check(wait_for(lambda: got(B, 'E (Hub)', 'E to B via A') and got(E, 'B', 'B to E via A') and
               got(A, 'E (Hub)', 'E to the acting hub') and got(E, 'A', 'acting hub to E'), 90),
      "3. chat E <-> B (relayed by A) and E <-> A")
check(wait_for(lambda: has(E, r"Delivered to B") and has(E, r"Delivered to A"), 60),
      "3. E saw the delivery receipts for B and A")
E.dest_combo.setCurrentText('Broadcast')
E.text_input.setText('broadcast from member E')
E.send_text()
check(wait_for(lambda: got_bc(A, 'E (Hub)', 'broadcast from member E') and got_bc(B, 'E (Hub)', 'broadcast from member E'),
               60), "3. E's broadcast reached A and B")
B.dest_combo.setCurrentText('Broadcast')
B.text_input.setText('broadcast from B')
B.send_text()
check(wait_for(lambda: got_bc(E, 'B', 'broadcast from B') and got_bc(A, 'B', 'broadcast from B'), 60),
      "3. B's broadcast reached E (member) and A")

# 4 -------------------------------------------------------------------------------------------------- take back
E.role_button()
t = time.time()
check(wait_for(lambda: ready(E, [A, B]), 120), "4. 'Take the hub role back': E runs the network, A and B follow "
      "(%.0f s)" % (time.time() - t))
say(E, 'B', 'E is the hub again')
say(B, 'E (Hub)', 'welcome back')
check(wait_for(lambda: got(B, 'E (Hub)', 'E is the hub again') and got(E, 'B', 'welcome back'), 60), "4. chat E <-> B")
process_events(1.0)
check(C.visible(E.autohub_btn) and not C.visible(A.autohub_btn), "4. 'Choose best hub now' back on E")

# ------------------------------------------------------------------------------------------------- summary
print("role switches (run_station.py would restart the flowgraph for each):")
for (tt, n, role, mode) in ROLE_LOG:
    print("   %5.0f s  %s -> %s at %s" % (tt - t0, n, role, L.mode_text(mode)))
print("engine swaps (same flowgraph): %s" % "; ".join(m[7:60] for m in logged('ENGINE ')))
bad = [(n, l) for n, w in wins.items() for l in w.chat_display.lines
       if 'Internal' in l or 'not accepting data' in l or 'stopped delivering' in l or 'Traceback' in l]
check(not bad, "no internal errors in any window%s" % (" %s" % bad[:3] if bad else ""))
errs = [m for _t, m in LINES.lines if 'Traceback' in m or 'Exception' in m]
check(not errs, "no exceptions in the protocol log%s" % (" %s" % errs[:2] if errs else ""))
print("XML-RPC calls per station:", {n: dict(c.calls) for n, c in CTL.items()})
print("emulator:", emu.stats())
print("\nRESULT:", "FAILED %s" % fails if fails else "ALL PASSED")
for d in list(STATE.values()) + list(RECV.values()):
    shutil.rmtree(d, ignore_errors=True)
os._exit(1 if fails else 0)
