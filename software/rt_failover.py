"""(v34) Real-time test of hub failover: the real hub.py / file_whatsappRING3.py windows (chat_ui + RadioLink
threads, including the ZeroMQ disconnect / reconnect around every role and rate request) with --failover, against
radio_emulator.py, whose flowgraphs restart with the other frequencies the way run_station.py does it for a
ROLE-SWITCH line.  In-process fakes for pyzmq and PyQt5.  Takes about 5 minutes (the failover timers are the real
ones).

    python rt_failover.py

What it does (docs/FAILOVER.md):
  1. E, A, B start with --failover (each with its own failover_state folder, as on three PCs); E has never named a
     successor, so it becomes the hub at once; A and B authenticate and get the signed succession list.
  2. 'Hand over hub role' on E: A runs the network, E listens; chat A <-> B.
  3. 'Take the hub role back' on E: E runs the network again; chat E <-> A, B.
  4. E's PC dies: after ~30 s A takes over; B follows; chat A <-> B.
  5. E is started again (a new window, same failover_state): it listens, finds A, A hands the network back.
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
import rt_compat as C                 # (v34) stand-ins for PyQt5/pyzmq, or the real ones with RT_REAL=1
os.environ['SDR_LAUNCHER'] = '1'         # this test does what run_station.py does for a ROLE-SWITCH

from rt_compat import process_events
import sdr_link as L
import radio_emulator as RE
import hub as HUBAPP
import file_whatsappRING3 as NODEAPP
import chat_ui

RESTART_S = 2.5                      # how long a flowgraph restart takes in the emulator
phy = L.PhyParams(samp_rate=48000)
ports = {'E': (5555, 5556, 5557), 'A': (6555, 6556, 6557), 'B': (7555, 7556, 7557)}
# hub E as recommended (--auto-gain): the emulator gives it manual RX gain, the level output (5557) and the gain
# control (XML-RPC 18080).  The nodes get --hub-auto-gain like run_station.py gives them, but their gain control
# address is empty here (on one PC there is only one), so as acting hub they must fall back to the SDR's AGC.
AUTO_GAIN = os.environ.get('RT_AUTOGAIN', '1') == '1'
emu = RE.Emulator([(n, L.HUB_ID if n == 'E' else L.NODE_MAP[n], "tcp://127.0.0.1:%d" % p[0],
                    "tcp://127.0.0.1:%d" % p[1]) for n, p in ports.items()], loss=0.005, phy=phy, seed=11,
                  levels={'A': -45.0, 'B': -55.0} if AUTO_GAIN else None, start_gain=50)
for port in emu.ports:
    if not (AUTO_GAIN and port.name == 'E'):         # E's level output comes from the emulator's gain model
        port.start_heartbeat(emu.ctx, emu.zmq, "tcp://127.0.0.1:%d" % ports[port.name][2])
PORT = {p.name: p for p in emu.ports}
STATE = {n: tempfile.mkdtemp(prefix="fo_state_%s_" % n) for n in ports}


def e_plan():
    """what run_station.py hub --failover does before it starts the hub's flowgraph: hub at once, or listen first on
    the node frequencies (then hub.py gets --start-role)"""
    plan, why = L.e_start_plan(L.FailoverStore(STATE['E'], 'E'))
    print("   run_station.py would start hub E: %s (%s)" % (plan, why))
    return plan


START = {'E': e_plan()}
if START['E'] != 'hub':
    PORT['E'].role = 'node'
    PORT['E'].radio = RE.N.TxRadio(emu.sim, phy, 'E', emu.ch, uplink=True)
emu.start()
RECV = {}
ROLE_LOG = []


def args_for(n):
    p = L.add_link_args(argparse.ArgumentParser())
    tx, rx, lv = ports[n]
    return p.parse_args(['--tx', 'tcp://127.0.0.1:%d' % tx, '--rx', 'tcp://127.0.0.1:%d' % rx,
                         '--levels', 'tcp://127.0.0.1:%d' % lv, '--watch-levels', '--samp-rate', '48000',
                         '--failover', '--state-dir', STATE[n]] + (['--start-role', START[n]] if n in START else []) +
                        ((['--auto-gain'] if n == 'E' else ['--hub-auto-gain', '--ctl', 'http://127.0.0.1:%d' % (18090 + 1 + 'AB'.index(n))])
                         if AUTO_GAIN else []))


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

    def announce_rate(rate, _port=port):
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


def ready(holder_win, members):
    """holder runs the hub role on air, every member follows it and is authenticated"""
    e = holder_win.engine
    if not (e.is_hub and e.switching is None):
        return False
    hid = e.holder
    for m in members:
        me = m.engine
        if me.is_hub or me.fol is None or me.fol['holder'] != hid or me.hub_key is None or me.auth_state is not None:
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
        self.f.write("%7.1f %-2s %s\n" % (time.time() - self.t0, who, r.getMessage()[:300]))
        self.f.flush()


if os.environ.get('RT_LOG'):
    logging.getLogger("sdr_link").addHandler(_StationLog(os.environ['RT_LOG']))
    logging.getLogger("sdr_link").setLevel(logging.INFO)
E, A, B = wins['E'], wins['A'], wins['B']
t0 = time.time()

# 1 -------------------------------------------------------------------------------------------------- start
check(wait_for(lambda: ready(E, [A, B]), 90), "1. hub E runs the network, A and B authenticated (%.0f s)"
      % (time.time() - t0))
check(wait_for(lambda: A.engine.my_rank is not None and B.engine.my_rank is not None, 60),
      "1. A and B hold E's signed succession list (ranks A=%s, B=%s)" % (A.engine.my_rank, B.engine.my_rank))
check(C.visible(E.role_btn) and C.text(E.role_btn) == "Hand over hub role", "1. E shows 'Hand over hub role'")


def gain_on(w):
    return sum(1 for l in w.chat_display.lines if 'Automatic receive gain is ON' in l)


if AUTO_GAIN:
    check(wait_for(lambda: gain_on(E) >= 1, 60), "1. E: automatic receive gain ON")
say(A, 'B', 'hello B')
say(B, 'E (Hub)', 'hello E')
check(wait_for(lambda: got(B, 'A', 'hello B') and got(E, 'B', 'hello E'), 60), "1. chat A->B and B->E")
s1 = 'A' if A.engine.my_rank == 1 else 'B'
S1, S2 = wins[s1], wins['B' if s1 == 'A' else 'A']
s2 = 'B' if s1 == 'A' else 'A'

# 2 -------------------------------------------------------------------------------------------------- hand over
E.role_button()
t = time.time()
check(wait_for(lambda: ready(S1, [S2]) and isinstance(E.engine, L.ListenerEngine), 60),
      "2. 'Hand over hub role': %s runs the network, E listens (%.0f s)" % (s1, time.time() - t))
process_events(0.5)
check(C.title(S1).endswith("ACTING HUB") and C.title(E).endswith("listening"), "2. titles: '%s' / '%s'"
      % (C.title(S1), C.title(E)))
check(C.text(E.role_btn) == "Take the hub role back", "2. E shows 'Take the hub role back'")
if AUTO_GAIN:
    process_events(12.0)             # the old gain control would re-apply the hub's manual gain within 5 s
    check(emu.gain.mode == 'fast_attack', "2. E listens with its flowgraph's own gain mode (now %s, %s dB): the hub's "
          "gain control stopped with the hub role" % (emu.gain.mode, emu.gain.rx_gain))
check(has(S2, r"now run by Node %s" % s1), "2. %s was told that %s runs the network" % (s2, s1))
say(S1, s2, 'from the acting hub')
say(S2, s1, 'to the acting hub')
check(wait_for(lambda: got(S2, s1, 'from the acting hub') and got(S1, s2, 'to the acting hub'), 60),
      "2. chat between %s (acting hub) and %s" % (s1, s2))

# 3 -------------------------------------------------------------------------------------------------- take back
E.role_button()
t = time.time()
check(wait_for(lambda: ready(E, [A, B]), 60), "3. 'Take the hub role back': E runs the network again (%.0f s)"
      % (time.time() - t))
say(E, s1, 'E is back 1')
say(E, s2, 'E is back 2')
check(wait_for(lambda: got(S1, 'E (Hub)', 'E is back 1') and got(S2, 'E (Hub)', 'E is back 2'), 60),
      "3. chat E -> A, B")
check(E.engine.term >= 3, "3. term rose with every move (%d)" % E.engine.term)
if AUTO_GAIN:
    check(wait_for(lambda: gain_on(E) >= 2, 60), "3. E: automatic receive gain ON again after the take-back")


# 4 -------------------------------------------------------------------------------------------------- E dies
process_events(12.0)                 # E notes it is alive every 10 s; then its PC 'dies'
check(A.engine.my_rank == (1 if s1 == 'A' else 2) and B.engine.my_rank == (1 if s1 == 'B' else 2),
      "3. the succession list kept its order through the two role moves (A=%s, B=%s)"
      % (A.engine.my_rank, B.engine.my_rank))
s1 = 'A' if A.engine.my_rank == 1 else 'B'          # (whatever the list says now: that one takes over)
S1, S2 = wins[s1], wins['B' if s1 == 'A' else 'A']
s2 = 'B' if s1 == 'A' else 'A'
E.link.stop()
PORT['E'].kill()
t_kill = time.time()
check(wait_for(lambda: S1.engine.is_hub, 75), "4. E died: %s took over after %.0f s" % (s1, time.time() - t_kill))
check(wait_for(lambda: ready(S1, [S2]), 60), "4. %s follows %s, authenticated (%.0f s after E died)"
      % (s2, s1, time.time() - t_kill))
check(has(S2, r"endorsed by hub E"), "4. %s checked that E endorsed %s" % (s2, s1))
say(S2, s1, 'after the crash')
say(S1, s2, 'acting hub after the crash')
check(wait_for(lambda: got(S1, s2, 'after the crash') and got(S2, s1, 'acting hub after the crash'), 60),
      "4. chat %s <-> %s under the acting hub" % (s1, s2))

# 5 -------------------------------------------------------------------------------------------------- E returns
START['E'] = e_plan()
check(START['E'] == 'listen', "5. E down for %.0f s: it listens first" % (time.time() - t_kill))
PORT['E'].revive('hub' if START['E'] == 'hub' else 'node')
E2 = make('E')
wins['E'] = E2
t_back = time.time()
check(wait_for(lambda: ready(E2, [A, B]), 120), "5. E started again: it found %s, got the network back (%.0f s)"
      % (s1, time.time() - t_back))
say(E2, s1, 'welcome back')
say(S2, 'E (Hub)', 'hello again E')
check(wait_for(lambda: got(S1, 'E (Hub)', 'welcome back') and got(E2, s2, 'hello again E'), 60),
      "5. chat E <-> nodes after the hand-back")
if AUTO_GAIN:
    check(wait_for(lambda: gain_on(E2) >= 1, 60), "5. E: automatic receive gain ON after the hand-back")
    check(any('Automatic receive gain is OFF' in l for l in S1.chat_display.lines),
          "4. acting hub %s: no gain control reachable in this test -> it said so and used the SDR's own AGC" % s1)

# ------------------------------------------------------------------------------------------------- summary
print("role switches (run_station.py would restart the flowgraph for each):")
for (tt, n, role, mode) in ROLE_LOG:
    print("   %5.0f s  %s -> %s at %s" % (tt - t0, n, role, L.mode_text(mode)))
for n, w in (('E', E), ('E2', E2), (s1, S1)):
    for l in w.chat_display.lines:
        if '[Gain]' in l:
            print("   %s gain: %s" % (n, re.sub(r"<[^>]+>", "", l)[:180]))
bad = [(n, l) for n, w in list(wins.items()) + [('E(old)', E)] for l in w.chat_display.lines
       if 'Internal' in l or 'not accepting data' in l or 'stopped delivering' in l or 'Traceback' in l]
check(not bad, "no internal errors in any window%s" % (" %s" % bad[:3] if bad else ""))
for n in STATE:
    print("   failover_state %s: %s" % (n, sorted(os.listdir(STATE[n]))))
print("emulator:", emu.stats())
print("\nRESULT:", "FAILED %s" % fails if fails else "ALL PASSED")
for d in list(STATE.values()) + list(RECV.values()):
    shutil.rmtree(d, ignore_errors=True)
os._exit(1 if fails else 0)
