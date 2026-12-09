"""(v38 protocol 8, 2026-11-26) QPSK radio packets of 4 chunks in the real programs.  python rt_pack.py 384000 [off]

Real-time: real hub/node GUI code + RadioLink threads against radio_emulator.py (which cuts the byte stream into
packets of the flowgraph's packet length, as stream_to_tagged_stream does), fakes for pyzmq and PyQt5.
  1. hub E and node A at a QPSK mode authenticate; a 40 KB file node -> hub, then one hub -> node, then a chat
  2. every byte the apps pushed went out in whole 204-byte packets (a partial packet would stall the flowgraph),
     and the packets carried items of 4 chunks
With 'off' both apps run with --no-packing (60-byte packets): the same steps, for comparing the times."""
import os
import re
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rt_compat as C                 # stand-ins for PyQt5/pyzmq, or the real ones with RT_REAL=1
import argparse
from rt_compat import process_events
import sdr_link as L
import radio_emulator as RE
import hub as HUBAPP
import file_whatsappRING3 as NODEAPP
import chat_ui

SR = float(sys.argv[1]) if len(sys.argv) > 1 else 384000
PACK = not (len(sys.argv) > 2 and sys.argv[2] == 'off')
L.PACKING = PACK
phy = L.PhyParams(samp_rate=SR, bits_per_symbol=2)
ports = {'E': (5555, 5556), 'A': (6555, 6556)}
emu = RE.Emulator([(n, L.HUB_ID if n == 'E' else L.NODE_MAP[n], "tcp://127.0.0.1:%d" % tx, "tcp://127.0.0.1:%d" % rx)
                   for n, (tx, rx) in ports.items()], loss=0.01, phy=phy, seed=7)

seen = {'packets': 0, 'bad_len': 0, 'items4': 0, 'leftover': 0}
for p in emu.ports:
    push0 = p.radio.push

    def spy(data, t, _push=push0, _p=p):
        u = _p.phy.pkt_len
        seen['packets'] += len(data) // u
        seen['bad_len'] += len(data) % u
        for k in range(0, len(data), u):
            pk = data[k:k + u]
            pos = 0
            while pos + 12 <= len(pk) and pk[pos:pos + 2] in L._DATA_MAGICS:
                c = (pk[pos + 10] >> 6) + 1
                seen['items4'] += c == 4
                pos += 12 + 48 * c
        return _push(data, t)
    p.radio.push = spy
emu.start()


def args_for(n):
    a = L.add_link_args(argparse.ArgumentParser())
    tx, rx = ports[n]
    return a.parse_args(['--tx', 'tcp://127.0.0.1:%d' % tx, '--rx', 'tcp://127.0.0.1:%d' % rx, '--samp-rate', str(SR),
                         '--bps', '2'] + ([] if PACK else ['--no-packing']))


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


check(hubw.engine.phy.pkt_len == (L.PACK_LEN if PACK else L.PKT_SIZE) == aw.engine.phy.pkt_len,
      "both apps: %d-byte radio packets at %s (%s)" % (hubw.engine.phy.pkt_len, L.mode_text((SR, 2)),
                                                       hubw.engine.phy.describe_short()))
check(wait_for(lambda: has(aw, "Hub Connection Authenticated"), 90), "A authenticated with the hub")
up = os.urandom(40000)
body, _ = L.pack_file("up.bin", up)
t0 = time.time()
aw.link.submit('send', L.HUB_ID, b'FIL:', body, {'label': 'up.bin'})
ok = wait_for(lambda: has(hubw, r"up\.bin"), 180)
t_up = time.time() - t0
check(ok, "a 40 KB file A -> hub arrived (%.1f s)" % t_up)
down = os.urandom(40000)
body, _ = L.pack_file("down.bin", down)
t0 = time.time()
hubw.link.submit('send', L.NODE_MAP['A'], b'FIL:', body, {'label': 'down.bin'})
ok = wait_for(lambda: has(aw, r"down\.bin"), 180)
t_down = time.time() - t0
check(ok, "a 40 KB file hub -> A arrived (%.1f s)" % t_down)
aw.dest_combo.setCurrentText("E (Hub)")
aw.text_input.setText("packed hello")
aw.send_text()
check(wait_for(lambda: has(hubw, "packed hello"), 60), "a chat A -> hub")
check(seen['bad_len'] == 0 and seen['packets'] > 0,
      "every push was whole %d-byte packets (%d packets)" % (phy.pkt_len, seen['packets']))
if PACK:
    check(seen['items4'] > 200, "packets carried items of 4 chunks (%d)" % seen['items4'])
check(not has(hubw, r"\[Version\]") and not has(aw, r"\[Version\]"), "no version warning")
print("\nTIMES %s: up %.1f s, down %.1f s" % ("packing on" if PACK else "packing off", t_up, t_down))
print("E:\n" + "\n".join("   " + re.sub(r"<[^>]+>", "", l)[:150] for l in hubw.chat_display.lines[-6:]))
print("FAILS:", fails)
os._exit(1 if fails else 0)
