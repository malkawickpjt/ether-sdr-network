"""rt_syspanel.py - (v39, 1 Dec) the chat window's system-message panel.

    python rt_syspanel.py                 (stand-ins for PyQt5 / pyzmq)
    set RT_REAL=1 & python rt_syspanel.py (real libraries)

Hub E and nodes A, B on the radio emulator, windows started with the panel on (the default of the program).
Checks: the [Security] / [System] lines are in the panel and not in the chat; a chat message and its ✓ line are in
the chat; unticking the box hides the panel and puts the next [..] line into the chat; ticking it again shows it.
"""
import os
os.environ['ETHER_SYS_IN_CHAT'] = '0'          # before rt_compat: start as the real program does (panel on)
import re
import sys
import time
import argparse
import tempfile
import rt_compat as C                            # noqa: F401
from rt_compat import process_events
import sdr_link as L
import radio_emulator as RE
import hub as HUBAPP
import file_whatsappRING3 as NODEAPP

phy = L.PhyParams(samp_rate=192000, bits_per_symbol=1)
ports = {'E': (5555, 5556), 'A': (6555, 6556), 'B': (7555, 7556)}
emu = RE.Emulator([(n, L.HUB_ID if n == 'E' else L.NODE_MAP[n], "tcp://127.0.0.1:%d" % tx, "tcp://127.0.0.1:%d" % rx)
                   for n, (tx, rx) in ports.items()], loss=0.0, phy=phy, seed=7)
emu.start()


def args_for(n):
    p = L.add_link_args(argparse.ArgumentParser())
    tx, rx = ports[n]
    return p.parse_args(['--tx', 'tcp://127.0.0.1:%d' % tx, '--rx', 'tcp://127.0.0.1:%d' % rx, '--samp-rate', '192000'])


os.environ['SDR_RECV_DIR'] = tempfile.mkdtemp(prefix="recv_sp_")
E = HUBAPP.HubParticipant(args_for('E'))
A = NODEAPP.PeripheralNode('A', args_for('A'))
B = NODEAPP.PeripheralNode('B', args_for('B'))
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


def lines(tb):
    return getattr(tb, 'lines', [])


def has(tb, pat):
    return any(re.search(pat, l) for l in lines(tb))


def tagged(tb):
    return [l for l in lines(tb) if re.sub(r"<[^>]+>", "", l).lstrip().startswith("[")]


check(A.sys_box.isChecked() and E.sys_box.isChecked(), "the box is ticked when a window opens")
check(wait_for(lambda: has(A.sys_display, "Hub Connection Authenticated"), 60), "A: [Security] line in the panel")
check(not has(A.chat_display, "Authenticated"), "A: ... and not in the chat")
check(len(tagged(E.sys_display)) >= 2 and not tagged(E.chat_display), "E: the start lines are in the panel, none in the chat")
A.dest_combo.setCurrentText('B')
A.text_input.setText('hello B')
A.send_text()
check(wait_for(lambda: has(B.chat_display, r"\[A\]:</b> hello B"), 60), "B: the message is in the chat")
check(wait_for(lambda: has(A.chat_display, "Delivered to B"), 30), "A: its delivered line is in the chat")
n_chat = len(lines(A.chat_display))
A.sys_box.setChecked(False)
check(not C.visible(A.sys_display),
      "unticked: the panel is hidden")
A.add_sys("<span style='color:blue;'><i>[Rate] a test line.</i></span>")
check(has(A.chat_display, r"\[Rate\] a test line") and has(A.sys_display, r"\[Rate\] a test line"),
      "unticked: a [..] line goes to the chat (and is kept in the panel)")
A.sys_box.setChecked(True)
A.add_sys("<i>[System] another test line.</i>")
check(not has(A.chat_display, "another test line") and has(A.sys_display, "another test line"),
      "ticked again: the next [..] line goes only to the panel")
check(len(lines(A.chat_display)) == n_chat + 1, "the chat got only the one line while unticked")
print("\nRESULT: " + ("ALL PASSED" if not fails else "FAILED: %s" % fails), flush=True)
os._exit(0 if not fails else 1)
