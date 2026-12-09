"""Real-time integration test: real hub.py / file_whatsappRING3.py GUI code + RadioLink threads,
against radio_emulator.py, using in-process fakes for pyzmq and PyQt5 (not installable here)."""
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


# ---------------------------------------------------------------- v25: files, urgent, confirm, cancel
def saved(w, name, data, timeout):
    def ok():
        for fn in os.listdir(w._recv):
            if fn.endswith("_" + name):
                with open(os.path.join(w._recv, fn), "rb") as f:
                    return f.read() == data
        return False
    return wait_for(ok, timeout)


def pick(path, data):
    with open(path, "wb") as f:
        f.write(data)
    QFileDialog.next_path = path


tmp = tempfile.mkdtemp(prefix="send_")
_r2 = random.Random(2)
clip = bytes(_r2.getrandbits(8) for _ in range(30000))
pick(os.path.join(tmp, "clip.mp4"), clip)
aw.dest_combo.setCurrentText('B')
t0 = time.time()
aw.send_raw_file()
check(wait_for(lambda: has(bw, r"clip\.mp4</b>"), 30 + 30000 / 47 * phy.t_frame * 4) and saved(bw, "clip.mp4", clip, 10),
      "file A->B saved intact by B (%.1fs)" % (time.time() - t0))
check(has(bw, r'href="file://[^"]*clip\.mp4">open</a>'), "B's chat has a link that opens the file")
from PyQt5.QtCore import QUrl
from PyQt5.QtGui import QDesktopServices
bw.chat_display.anchorClicked.emit(QUrl("file:///x/clip.mp4"))
check(QDesktopServices.opened and QDesktopServices.opened[-1].toString() == "file:///x/clip.mp4",
      "clicking a link hands it to the system (opens with the default program)")
notes = b"".join(b"line %d: the quick brown fox jumps over the lazy dog\n" % i for i in range(4000))
pick(os.path.join(tmp, "notes.txt"), notes)
bw.dest_combo.setCurrentText('E (Hub)')
t0 = time.time()
bw.send_file()                                   # Attach with a non-picture: goes as a file
check(wait_for(lambda: has(hubw, r"notes\.txt</b>"), 60) and saved(hubw, "notes.txt", notes, 10),
      "text file B->hub via Attach, compressed, saved intact (%.1fs)" % (time.time() - t0))
check(has(bw, r"compressed from"), "B was told the file was compressed")
alerts = QApplication.alerts
hubw.dest_combo.setCurrentText('A')
hubw.urgent_box.setChecked(True)
hubw.text_input.setText("fire drill now")
hubw.send_text()
check(not hubw.urgent_box.isChecked(), "urgent box clears itself after sending")
check(wait_for(lambda: has(aw, r"\[URGENT\].*fire drill now"), 30), "urgent text shown as URGENT at A")
check(QApplication.alerts > alerts, "A's window was flashed for the urgent message")
big = os.urandom(min(2800000, int(1000000 * SR / 48000)))
pick(os.path.join(tmp, "big.zip"), big)
QMessageBox.answers[:] = [QMessageBox.No]
n_asked = len(QMessageBox.asked)
aw.dest_combo.setCurrentText('B')
aw.send_raw_file()
check(wait_for(lambda: has(aw, r"Not sent: big\.zip"), 20), "large file: asked first, 'No' sends nothing")
check(len(QMessageBox.asked) == n_asked + 1 and "about" in QMessageBox.asked[-1][1], "the question gave the time")
QMessageBox.answers[:] = [QMessageBox.Yes]
aw.send_raw_file()
check(wait_for(lambda: C.visible(aw.cancel_btn), 30), "Cancel button appears while the file is sent")
check(wait_for(lambda: C.visible(bw.rx_bar) and "Receiving" in C.fmt(bw.rx_bar), 60), "B shows the incoming transfer")
pump(8)
QMessageBox.answers[:] = [QMessageBox.Yes]
aw.cancel_transfers()
check(wait_for(lambda: has(aw, r"Cancelled: big\.zip"), 20), "A: cancelled")
check(wait_for(lambda: has(bw, r"cancelled a transfer to you"), 30), "B told about the cancel")
check(wait_for(lambda: not C.visible(aw.cancel_btn), 10), "Cancel button hidden again")
say('A', 'B', 'still talking after the cancel')
check(wait_for(lambda: has(bw, r"\[A\]:</b> still talking after the cancel"), 30), "chat works after the cancel")
check(not any(fn.endswith("big.zip") for fn in os.listdir(bw._recv)), "nothing half-saved at B")

print("status A:", C.label(aw.status_label))
print("status E:", C.label(hubw.status_label))
print("emulator:", emu.stats())
print("\nA log:"); print("\n".join("   " + l[:150] for l in aw.chat_display.lines))
print("\nE log:"); print("\n".join("   " + l[:150] for l in hubw.chat_display.lines))
check(emu.stats().get('collision_real', 0) == 0, "no uplink collisions")
check(not any('Internal' in l for w in wins.values() for l in w.chat_display.lines), "no internal errors")
print("\nRESULT:", "FAILED %s" % fails if fails else "ALL PASSED")
os._exit(1 if fails else 0)
