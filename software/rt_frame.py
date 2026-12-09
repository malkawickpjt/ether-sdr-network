"""(v38, 2026-11-26) the 12-byte header in the real programs.  python rt_frame.py 192000

Real-time: real hub/node GUI code + RadioLink threads against radio_emulator.py, fakes for pyzmq and PyQt5.
  1. hub E and node A (both with the 12-byte header) authenticate and send a file node -> hub (48-byte payloads)
  2. an older station (frames in the old format, magic AABB, separate destination and source bytes) transmits on
     node B's port: the hub shows the red [Version] line once, and keeps working with A."""
import os
import re
import struct
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rt_compat as C                 # stand-ins for PyQt5/pyzmq, or the real ones with RT_REAL=1
import argparse
import zmq
from rt_compat import process_events
import sdr_link as L
import radio_emulator as RE
import hub as HUBAPP
import file_whatsappRING3 as NODEAPP
import chat_ui

SR = float(sys.argv[1]) if len(sys.argv) > 1 else 192000
phy = L.PhyParams(samp_rate=SR, bits_per_symbol=1)
ports = {'E': (5555, 5556), 'A': (6555, 6556), 'B': (7555, 7556)}
emu = RE.Emulator([(n, L.HUB_ID if n == 'E' else L.NODE_MAP[n], "tcp://127.0.0.1:%d" % tx, "tcp://127.0.0.1:%d" % rx)
                   for n, (tx, rx) in ports.items()], loss=0.02, phy=phy, seed=5)
emu.start()


def args_for(n):
    p = L.add_link_args(argparse.ArgumentParser())
    tx, rx = ports[n]
    return p.parse_args(['--tx', 'tcp://127.0.0.1:%d' % tx, '--rx', 'tcp://127.0.0.1:%d' % rx, '--samp-rate', str(SR)])


os.environ['SDR_RECV_DIR'] = tempfile.mkdtemp(prefix="recv_")
hubw = HUBAPP.HubParticipant(args_for('E'))
aw = NODEAPP.PeripheralNode('A', args_for('A'))


def wait_for(cond, timeout):
    end = time.time() + timeout
    while time.time() < end:
        process_events(0.05)
        if cond():
            return True
    return False


def has(w, pat):
    return any(re.search(pat, l) for l in w.chat_display.lines)


fails = []


def check(c, msg):
    print(("PASS " if c else "FAIL ") + msg, flush=True)
    if not c:
        fails.append(msg)


check(L.PAYLOAD_SIZE == 48, "payload 48 bytes per frame")
check(wait_for(lambda: has(aw, "Hub Connection Authenticated"), 90), "A authenticated with the hub")
pic = os.urandom(6000)
body, _ = L.pack_file("pic.bin", pic)
t0 = time.time()
aw.link.submit('send', L.HUB_ID, b'FIL:', body, {'label': 'pic.bin'})
check(wait_for(lambda: has(hubw, r"pic\.bin"), 120), "a 6 KB file A -> hub arrived (%.1f s)" % (time.time() - t0))
check(not has(hubw, r"\[Version\]"), "no version warning while every station runs this version")

# an older station on B's port: lead-in fillers, then 20 frames in the old format, as its reply would be
ctx = zmq.Context()
push = ctx.socket(zmq.PUSH)
push.connect("tcp://127.0.0.1:%d" % ports['B'][0])
old = [struct.pack(">HIHHBBB47s", L.OLD_MAGIC_NODE, 0x0BADF00D, i, 20, 47, L.HUB_ID, 2, bytes(47)) for i in range(20)]
time.sleep(0.5)
push.send(L.FILLER * 4 + b"".join(old) + L.FILLER * 4)
check(wait_for(lambda: has(hubw, r"\[Version\] Another station runs an older version"), 30),
      "hub: red [Version] line about the station in the old format")
n = len([l for l in hubw.chat_display.lines if "[Version]" in l])
push.send(L.FILLER * 4 + b"".join(old) + L.FILLER * 4)
time.sleep(3)
process_events(0.5)
check(len([l for l in hubw.chat_display.lines if "[Version]" in l]) == n == 1, "the line is shown once")
aw.dest_combo.setCurrentText("E (Hub)")
aw.text_input.setText("still here")
aw.send_text()
check(wait_for(lambda: has(hubw, "still here"), 60), "A and the hub still talk")
print("\nE:\n" + "\n".join("   " + re.sub(r"<[^>]+>", "", l)[:150] for l in hubw.chat_display.lines[-8:]))
print("FAILS:", fails)
os._exit(1 if fails else 0)
