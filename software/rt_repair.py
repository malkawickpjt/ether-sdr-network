"""(v38, 2026-11-25) a broadcast big file: a part one node missed is sent to that node again.  python rt_repair.py 768000

Real-time: real hub/node GUI code + RadioLink threads against radio_emulator.py, fakes for pyzmq and PyQt5.
  1. the hub broadcasts a file in 4 parts; node B is switched off during part 2 and back on - B must end up with the
     whole file (part 2, and any part sent while it was away, are sent to B again after the last part)
  2. node A broadcasts a file in 4 parts; node C is switched off during part 2 - the same at C
  3. a part that arrives again after the file is complete is ignored
The give-up times for an offline receiver are shortened (60 s / 600 s -> 15 s) so that the test takes minutes."""
import os
import re
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rt_compat as C                 # stand-ins for PyQt5/pyzmq, or the real ones with RT_REAL=1
import argparse
from rt_compat import process_events, QFileDialog
import sdr_link as L
import radio_emulator as RE
import hub as HUBAPP
import file_whatsappRING3 as NODEAPP
import chat_ui

SR = float(sys.argv[1]) if len(sys.argv) > 1 else 768000
BPS = int(os.environ.get('SDR_BPS', '1'))
L.ABSENT_FAIL_S = 15.0
L.ABSENT_FAIL_FWD_S = 15.0
phy = L.PhyParams(samp_rate=SR, bits_per_symbol=BPS)
ports = {'E': (5555, 5556), 'A': (6555, 6556), 'B': (7555, 7556), 'C': (8555, 8556)}
emu = RE.Emulator([(n, L.HUB_ID if n == 'E' else L.NODE_MAP[n], "tcp://127.0.0.1:%d" % tx, "tcp://127.0.0.1:%d" % rx)
                   for n, (tx, rx) in ports.items()], loss=0.03, phy=phy, seed=11)
emu.start()
port = {p.name: p for p in emu.ports}
RECV = {}


def args_for(n):
    p = L.add_link_args(argparse.ArgumentParser())
    tx, rx = ports[n]
    return p.parse_args(['--tx', 'tcp://127.0.0.1:%d' % tx, '--rx', 'tcp://127.0.0.1:%d' % rx, '--samp-rate', str(SR),
                         '--bps', str(BPS)])


def make(n):
    RECV[n] = tempfile.mkdtemp(prefix="recv_%s_" % n)
    os.environ['SDR_RECV_DIR'] = RECV[n]
    w = HUBAPP.HubParticipant(args_for('E')) if n == 'E' else NODEAPP.PeripheralNode(n, args_for(n))
    w._recv = RECV[n]
    return w


_orig_dir = chat_ui.received_dir
chat_ui.received_dir = lambda: getattr(chat_ui, '_cur_recv', None) or _orig_dir()
wins = {n: make(n) for n in ('E', 'A', 'B', 'C')}
for _w in wins.values():              # received_dir() is read when a file arrives: route by window
    _orig_save = _w._save_worker

    def _sv(src, body, broadcast, urgent, _w=_w, _orig_save=_orig_save):
        chat_ui._cur_recv = _w._recv
        _orig_save(src, body, broadcast, urgent)
    _w._save_worker = _sv
hubw, aw, bw, cw = wins['E'], wins['A'], wins['B'], wins['C']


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


def saved(w, name, data):
    for fn in os.listdir(w._recv):
        if fn.endswith("_" + name) and os.path.isfile(os.path.join(w._recv, fn)):
            with open(os.path.join(w._recv, fn), "rb") as f:
                if f.read() == data:
                    return True
    return False


def copies(w, name):
    return len([fn for fn in os.listdir(w._recv) if fn.endswith("_" + name)])


fails = []


def check(c, msg):
    print(("PASS " if c else "FAIL ") + msg, flush=True)
    if not c:
        fails.append(msg)


def off_during_part(sender, name, k, secs):
    """switch station `name` off while `sender` sends part k, for `secs` seconds"""
    ok = wait_for(lambda: sender._parts_file is not None and sender._parts_file['k'] >= k, 120)
    pump(1.0)
    port[name].alive = False
    print("   %s switched off during part %d" % (name, k), flush=True)
    pump(secs)
    port[name].alive = True
    print("   %s back on" % name, flush=True)
    return ok


t0 = time.time()
check(wait_for(lambda: all(has(w, "Hub Connection Authenticated") for w in (aw, bw, cw)), 90),
      "A, B and C authenticated with the hub (%.1fs)" % (time.time() - t0))
chat_ui.PART_RAW = 20000
tmp = tempfile.mkdtemp(prefix="send_")

# 1. hub -> broadcast, B away during part 2
data1 = os.urandom(75000)
p1 = os.path.join(tmp, "video1.mp4")
open(p1, 'wb').write(data1)
QFileDialog.next_path = p1
hubw.dest_combo.setCurrentText('Broadcast')
t0 = time.time()
hubw.send_raw_file()
check(off_during_part(hubw, 'B', 2, 25), "part 2 under way when B went off")
check(wait_for(lambda: all(saved(w, "video1.mp4", data1) for w in (aw, bw, cw)), 400),
      "hub broadcast: A, B and C all have the whole file (%.1fs)" % (time.time() - t0))
check(wait_for(lambda: hubw._parts_file is None, 200), "hub finished the file")
check(has(hubw, r"did not reach Node B - it will be sent again"), "hub said which node missed a part")
check(has(hubw, r"Sending part \d of 4 of video1\.mp4 to Node B again"), "hub sent the missed part to B again")
check(has(hubw, r"the missed parts? arrived - every node has all 4 parts"), "hub said every node has all parts")
check(copies(aw, "video1.mp4") == 1 and copies(cw, "video1.mp4") == 1 and copies(bw, "video1.mp4") == 1,
      "one copy of the file at each node")
pump(10)

# 2. A -> broadcast, C away during part 2 (the hub forwards; its receipt names the nodes)
data2 = os.urandom(70000)
p2 = os.path.join(tmp, "video2.mp4")
open(p2, 'wb').write(data2)
QFileDialog.next_path = p2
aw.dest_combo.setCurrentText('Broadcast')
t0 = time.time()
aw.send_raw_file()
check(off_during_part(aw, 'C', 2, 45), "part 2 under way when C went off")
check(wait_for(lambda: all(saved(w, "video2.mp4", data2) for w in (hubw, bw, cw)), 500),
      "A's broadcast: E, B and C all have the whole file (%.1fs)" % (time.time() - t0))
check(wait_for(lambda: aw._parts_file is None, 300), "A finished the file")
check(has(aw, r"did not reach Node C"), "A said which node missed a part")
check(has(aw, r"the missed parts? arrived - every node has all 4 parts"), "A said every node has all parts")

# 3. a part that arrives again after the file is complete is ignored (no new parts folder, no second file)
body, _ = L.pack_file("~P%s_002of004~video1.mp4" % chat_ui.hashlib.sha256(data1).hexdigest()[:12],
                      data1[20000:40000])
n_lines = len(bw.chat_display.lines)
bw.on_file(L.HUB_ID, body, False, False)
pump(3)
check(not [d for d in os.listdir(bw._recv) if d.startswith("parts_")] and copies(bw, "video1.mp4") == 1
      and not [l for l in bw.chat_display.lines[n_lines:] if "video1" in l],
      "a part sent again after the file was complete is ignored")
check(not [l for l in bw.chat_display.lines if "stopped arriving" in l],
      "no red 'stopped arriving' line at B for the broadcast parts it missed")

for n, w in (('E', hubw), ('A', aw), ('B', bw), ('C', cw)):
    print("\n%s:" % n)
    print("\n".join("   " + re.sub(r"<[^>]+>", "", l)[:150] for l in w.chat_display.lines[-12:]))
print("FAILS:", fails)
os._exit(1 if fails else 0)
