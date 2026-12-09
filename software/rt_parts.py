"""(v37, 2026-11-20) big files in parts: A->B, hub->A, cancel in the middle (radio emulator, fakes). python rt_parts.py 768000
Real-time: real hub/node GUI code + RadioLink threads against radio_emulator.py, fakes for pyzmq and PyQt5."""
import base64
import os
import random
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rt_compat as C                 # (v34) stand-ins for PyQt5/pyzmq, or the real ones with RT_REAL=1
import tempfile
RECV = {}

import argparse
from rt_compat import process_events, QFileDialog, QMessageBox
from PyQt5.QtWidgets import QApplication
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
                   for n, (tx, rx) in ports.items()], loss=0.03, phy=phy, seed=5)
emu.start()


def args_for(n):
    p = L.add_link_args(argparse.ArgumentParser())
    tx, rx = ports[n]
    return p.parse_args(['--tx', 'tcp://127.0.0.1:%d' % tx, '--rx', 'tcp://127.0.0.1:%d' % rx, '--samp-rate', str(SR),
                         '--bps', str(BPS)])


def make(n):
    # every station saves received files in its own folder (on the real network they are different PCs)
    RECV[n] = tempfile.mkdtemp(prefix="recv_%s_" % n)
    os.environ['SDR_RECV_DIR'] = RECV[n]
    w = HUBAPP.HubParticipant(args_for('E')) if n == 'E' else NODEAPP.PeripheralNode(n, args_for(n))
    w._recv = RECV[n]
    return w


import chat_ui
_orig_dir = chat_ui.received_dir
chat_ui.received_dir = lambda: getattr(chat_ui, '_cur_recv', None) or _orig_dir()
hubw, aw, bw = make('E'), make('A'), make('B')
for _w in (hubw, aw, bw):          # received_dir() is read when a file arrives: route by window
    _orig_save = _w._save_worker
    def _sv(src, body, broadcast, urgent, _w=_w, _orig_save=_orig_save):
        chat_ui._cur_recv = _w._recv
        _orig_save(src, body, broadcast, urgent)
    _w._save_worker = _sv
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

def saved(w, name, data, timeout):
    def ok():
        for fn in os.listdir(w._recv):
            if fn.endswith("_" + name) and os.path.isfile(os.path.join(w._recv, fn)):
                with open(os.path.join(w._recv, fn), "rb") as f:
                    return f.read() == data
        return False
    return wait_for(ok, timeout)

chat_ui.PART_RAW = 20000
tmp = tempfile.mkdtemp(prefix="send_")
data = os.urandom(70000)
p = os.path.join(tmp, "movie.mp4"); open(p, 'wb').write(data)
QFileDialog.next_path = p
aw.dest_combo.setCurrentText('B')
t0 = time.time()
aw.send_raw_file()
check(saved(bw, "movie.mp4", data, 400), "A->B 70 KB in 4 parts reassembled at B (%.1fs)" % (time.time() - t0))
check(has(bw, r"part 1 of 4|part 2 of 4|part 3 of 4"), "B showed part progress")
check(not [d for d in os.listdir(bw._recv) if d.startswith("parts_")], "B's parts folder removed")
data2 = os.urandom(45000)
p2 = os.path.join(tmp, "dump.bin"); open(p2, 'wb').write(data2)
QFileDialog.next_path = p2
hubw.dest_combo.setCurrentText('A')
t0 = time.time()
hubw.send_raw_file()
check(saved(aw, "dump.bin", data2, 400), "hub->A 45 KB in 3 parts (%.1fs)" % (time.time() - t0))
# cancel in the middle of a split file
data3 = os.urandom(100000)
p3 = os.path.join(tmp, "cancel_me.bin"); open(p3, 'wb').write(data3)
QFileDialog.next_path = p3
aw.dest_combo.setCurrentText('E (Hub)')
aw.send_raw_file()
check(wait_for(lambda: C.visible(aw.cancel_btn), 60), "Cancel button during a split file")
QMessageBox.answers[:] = [QMessageBox.Yes]
aw.cancel_transfers()
check(wait_for(lambda: has(aw, r"part\(s\) not sent"), 10), "remaining parts dropped on cancel")
pump(30)
check(not any(fn.endswith("cancel_me.bin") for fn in os.listdir(hubw._recv)), "no cancelled file assembled")
pump(5)
# one big file at a time
data4 = os.urandom(90000)
p4 = os.path.join(tmp, "resume_me.bin"); open(p4, 'wb').write(data4)
p5 = os.path.join(tmp, "second.bin"); open(p5, 'wb').write(os.urandom(50000))
aw.dest_combo.setCurrentText('B')
QFileDialog.next_path = p4
aw.send_raw_file()
QFileDialog.next_path = p5
aw.send_raw_file()
check(has(aw, r"resume_me\.bin is still being sent"), "a second big file is refused while one is sent")
# a failure in the middle: stop, then the same file again continues where it stopped
check(wait_for(lambda: aw._parts_file is not None and aw._parts_file['k'] >= 3, 120), "part 3 under way")
aw.sig.sys_msg.emit("<span style='color:red;'><i>\u2717 Could not reach the hub - message to B not sent.</i></span>")
check(has(aw, r"sending stopped .*continue from part 3 of 5"), "stops after a failed part and says where it continues")
check(aw._parts_file is None and not aw._parts_q, "no more parts queued after the failure")
pump(20)
QFileDialog.next_path = p4
t0 = time.time()
aw.send_raw_file()
check(has(aw, r"continuing from part 3 of 5"), "the same file again continues from part 3")
check(saved(bw, "resume_me.bin", data4, 400), "file complete at B after the resume (%.1fs)" % (time.time() - t0))
check(wait_for(lambda: aw._parts_file is None, 60) and not aw._parts_resume, "resume point cleared when done")
say('A', 'B', 'after parts')
check(wait_for(lambda: has(bw, r"after parts"), 30), "chat fine afterwards")
print("\nA:"); print("\n".join("   " + l[:160] for l in aw.chat_display.lines[-14:]))
print("\nB:"); print("\n".join("   " + l[:160] for l in bw.chat_display.lines[-12:]))
print("FAILS:", fails)
os._exit(1 if fails else 0)
