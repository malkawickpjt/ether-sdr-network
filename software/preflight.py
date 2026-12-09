"""
preflight.py - (v34) run this on EVERY PC before a test with the SDRs.  It takes about half a minute, changes nothing
(except a few test files it deletes again), and says READY or exactly what to fix.  It catches what would otherwise
cost SDR time: a missing package, a different version of the files on one PC, a port still held by an old flowgraph,
an SDR that does not answer, a folder that cannot be written, or a Python that cannot run the protocol code.

    python preflight.py hub                 (on the hub PC)
    python preflight.py node --node A       (on node A's PC; B, C, D likewise)
    python preflight.py hub --sdr-ip 192.168.1.10 --no-selftest
    python preflight.py hub --app-test      (once, on one PC: also runs the real windows with --failover, then with
                                             --failover --auto-hub, then with --pilot, against a simulated radio -
                                             about 13 min - checks the whole program on this Python)
(v35: it also checks that run_station.py can give this PC's flowgraph the frequency control that --auto-hub's
listening turns use, and simulates a listening turn and an automatic hub move.  v36: the pilot estimator of --pilot
- its self-test on this PC's numpy and the flowgraph copies with it - and a simulated run with pilot SNR.
v37: simulated late join and a mode chosen by hand.)

Use the same Python as for run_station.py (radioconda).  It writes its report to logs\\preflight_<station>_<time>.txt.
Compare the line "FOLDER FINGERPRINT" between the PCs: it must be identical everywhere.
"""

import argparse
import contextlib
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
KNOWN_GOOD_MD5 = "de54466203c0dc2d224023457a325bb6"      # the tranceiver.py that worked on 2026-10-08
CORE_FILES = ["sdr_link.py", "chat_ui.py", "run_station.py", "hub.py", "file_whatsappRING3.py", "linktest.py",
              "tranceiver_v23_worked.py"]
PORTS = [(5555, "flowgraph TX input (ZMQ)"), (5556, "flowgraph RX output (ZMQ)"), (5557, "level output (ZMQ)"),
         (5558, "pilot estimator (ZMQ, v36 --pilot)"), (18080, "gain control (XML-RPC)")]

RESULTS = []          # (status, text)
LINES = []


def out(line=""):
    print(line, flush=True)
    LINES.append(line)


def res(status, text, fix=None):
    RESULTS.append((status, text))
    out("  [%-4s] %s" % (status, text))
    if fix and status != "OK":
        out("         -> %s" % fix)


def sha(path, n=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()[:n] if n else h.hexdigest()


def md5(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


def quiet_run(cmd, timeout):
    flags = 0x08000000 if sys.platform == "win32" else 0           # CREATE_NO_WINDOW
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, creationflags=flags)
    return r.returncode, r.stdout.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------------------------------------- checks
def check_python():
    out("Python and packages")
    v = sys.version_info
    res("OK" if v >= (3, 8) else "FAIL", "Python %d.%d.%d at %s" % (v[0], v[1], v[2], sys.executable),
        "use the radioconda Python (the one GNU Radio runs with)")
    if "conda" not in sys.executable.lower() and "radioconda" not in sys.prefix.lower():
        res("WARN", "this does not look like the radioconda Python", "start it from the radioconda prompt")
    for mod, label, need in (("numpy", "numpy", True), ("zmq", "pyzmq", True), ("PyQt5.QtCore", "PyQt5", True),
                             ("cryptography", "cryptography", True), ("gnuradio.gr", "GNU Radio", True),
                             ("gnuradio.iio", "gr-iio (Pluto blocks)", True), ("gnuradio.zeromq", "gr-zeromq", True),
                             ("gnuradio.digital", "gr-digital", True), ("gnuradio.qtgui", "gr-qtgui", True),
                             ("gnuradio.analog", "gr-analog", True), ("gnuradio.blocks", "gr-blocks", True),
                             ("gnuradio.filter", "gr-filter", True), ("gnuradio.fft", "gr-fft", True),
                             ("gnuradio.eng_arg", "gnuradio.eng_arg", True), ("pmt", "pmt", True), ("sip", "sip", True),
                             ("PyQt5.QtMultimedia", "PyQt5.QtMultimedia (sound)", False)):
        try:
            m = __import__(mod, fromlist=["x"])
            ver = getattr(m, "__version__", None)
            if mod == "zmq":
                ver = "%s (libzmq %s)" % (m.__version__, m.zmq_version())
            elif mod == "PyQt5.QtCore":
                ver = m.PYQT_VERSION_STR
            elif mod == "gnuradio.gr":
                ver = m.version()
            res("OK", "%s %s" % (label, ver or "(imported)"))
        except Exception as e:
            res("FAIL" if need else "WARN", "%s cannot be imported: %s: %s" % (label, type(e).__name__, e),
                "install it into this Python (radioconda has all of them)")


def check_files():
    out("")
    out("Program files (this folder: %s)" % HERE)
    missing = [f for f in CORE_FILES if not os.path.isfile(os.path.join(HERE, f))]
    for f in missing:
        res("FAIL", "%s is missing" % f, "copy the WHOLE folder to this PC again")
    have = [f for f in CORE_FILES if f not in missing]
    for f in have:
        out("         %-26s build %s" % (f, sha(os.path.join(HERE, f), 6)))
    if "tranceiver_v23_worked.py" in have:
        m = md5(os.path.join(HERE, "tranceiver_v23_worked.py"))
        res("OK" if m == KNOWN_GOOD_MD5 else "FAIL", "flowgraph tranceiver_v23_worked.py md5 %s%s"
            % (m, " (= the one that worked on 2026-10-08)" if m == KNOWN_GOOD_MD5 else " - NOT the one that worked"),
            "copy the folder again; never regenerate the flowgraph from tranceiver23.grc")
    h = hashlib.sha256()
    for f in sorted(have):
        h.update(f.encode() + bytes.fromhex(sha(os.path.join(HERE, f))))
    fp = h.hexdigest()[:8]
    out("")
    out("  FOLDER FINGERPRINT %s  - must be the same on every PC (sdr_link.py build %s)"
        % (fp, sha(os.path.join(HERE, "sdr_link.py"), 6) if "sdr_link.py" in have else "?"))
    gen = [f for f in os.listdir(HERE) if f.startswith("tranceiver_station_")]
    if gen:
        out("         (%d flowgraph copies from earlier runs are here - harmless, run_station.py rewrites them)"
            % len(gen))
    return fp


def port_state(port):
    """'free', 'busy' (a program listens there) or 'closing' (connections of a program that just ended are still
    closing - free again within a minute or two)"""
    c = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    c.settimeout(0.5)
    try:
        c.connect(("127.0.0.1", port))
        return 'busy'
    except OSError:
        pass
    finally:
        c.close()
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return 'free'
    except OSError:
        return 'closing'
    finally:
        s.close()


def check_ports():
    out("")
    out("Local ports (must be free: no flowgraph or app of an earlier run may still be running)")
    for port, what in PORTS:
        st = port_state(port)
        if st == 'free':
            res("OK", "port %d free (%s)" % (port, what))
        elif st == 'busy':
            res("FAIL", "port %d is in use (%s): a program still listens there" % (port, what),
                "close every python / GNU Radio window of an earlier run (Task Manager: end python.exe), then retry")
        else:
            res("WARN", "port %d (%s): connections of a program that just ended are still closing" % (port, what),
                "wait a minute before starting (run_station.py also retries by itself)")


def check_folder():
    out("")
    out("Folders")
    n = len(HERE)
    res("OK" if n <= 150 else "WARN", "path length of this folder: %d characters" % n,
        "a shorter folder path is safer (Windows' 260-character limit); received files then go to "
        "%s\\SDR_received_files" % os.path.expanduser("~"))
    for sub in ("logs", "failover_state"):
        d = os.path.join(HERE, sub)
        try:
            existed = os.path.isdir(d)
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, "_preflight_test.tmp")
            with open(p, "w") as f:
                f.write("test")
            os.replace(p, p + "2")
            os.remove(p + "2")
            if not existed and sub == "failover_state":
                os.rmdir(d)
            res("OK", "%s\\ can be written" % sub)
        except OSError as e:
            res("FAIL", "%s\\ cannot be written: %s" % (sub, e), "copy the folder to a place you can write (Documents)")
    try:
        free = shutil.disk_usage(HERE).free / 1e9
        res("OK" if free > 1.0 else "WARN", "%.1f GB free on this disk" % free, "free some disk space (logs, files)")
    except OSError:
        pass


def check_state(role, node):
    out("")
    out("Failover state (only used with --failover)")
    letter = "E" if role == "hub" else node
    d = os.path.join(HERE, "failover_state")
    p = os.path.join(d, "state_%s.json" % letter)
    k = os.path.join(d, "key_%s.pem" % letter)
    if not os.path.exists(p) and not os.path.exists(k):
        out("         none yet (made at the first start with --failover)")
        return
    try:
        with open(p, encoding="utf-8") as f:
            st = json.load(f)
    except Exception as e:
        res("WARN", "state_%s.json cannot be read (%s)" % (letter, e),
            "delete the failover_state folder on EVERY PC (or on none) and start again")
        return
    parts = ["term %s" % st.get("term", 0)]
    if st.get("orig"):
        parts.append("hub E's key %s... pinned" % st["orig"][:12])
    if st.get("hinf"):
        try:
            h = json.loads(st["hinf"])
            parts.append("successors %s" % ", ".join(a for a, _ in h.get("succ", [])))
        except Exception:
            pass
    if st.get("alive"):
        parts.append("hub last alive %.0f min ago" % ((time.time() - float(st["alive"])) / 60.0))
    out("         %s: %s" % (letter, "; ".join(parts)))
    if role == "hub" and not os.path.exists(k) and st.get("hinf_issued"):
        res("WARN", "the hub's key file is missing but it has named successors before",
            "the nodes will refuse the hub: delete the failover_state folder on EVERY PC")


def check_sdr(ip):
    out("")
    out("SDR at %s" % ip)
    try:
        if sys.platform == "win32":
            rc, txt = quiet_run(["ping", "-n", "2", "-w", "1000", ip], 10)
        else:
            rc, txt = quiet_run(["ping", "-c", "2", "-W", "1", ip], 10)
        ok = rc == 0 and ("TTL=" in txt.upper())
        res("OK" if ok else "FAIL", "ping %s: %s" % (ip, "answers" if ok else "no answer"),
            "check the SDR's power and Ethernet cable, and this PC's adapter address (192.168.1.x, not .10)")
    except Exception as e:
        res("WARN", "ping could not run: %s" % e)
    try:
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        u.connect((ip, 9))
        local = u.getsockname()[0]
        u.close()
        same = local.rsplit(".", 1)[0] == ip.rsplit(".", 1)[0]
        res("OK" if same and local != ip else "WARN", "this PC reaches it from %s" % local,
            "the Ethernet adapter to the SDR should have a fixed address in %s.x (e.g. %s.100)"
            % (ip.rsplit(".", 1)[0], ip.rsplit(".", 1)[0]))
    except OSError as e:
        res("WARN", "no route to %s: %s" % (ip, e))
    exe = None
    for name in ("iio_info", "iio_info.exe"):
        exe = exe or shutil.which(name)
    for dd in (os.path.join(sys.prefix, "Library", "bin"), os.path.join(sys.prefix, "bin")):
        for name in ("iio_info.exe", "iio_info"):
            if exe is None and os.path.isfile(os.path.join(dd, name)):
                exe = os.path.join(dd, name)
    if exe is None:
        out("         (iio_info not found - skipped; it is not needed to run)")
        return
    try:
        rc, txt = quiet_run([exe, "-u", "ip:%s" % ip], 20)
        if "ad9361-phy" in txt:
            fw = [l.strip() for l in txt.splitlines() if "fw_version" in l or "hw_model:" in l]
            res("OK", "the SDR answers on IIO: %s" % "; ".join(fw[:2]))
        else:
            res("FAIL", "the SDR does not answer on IIO (%s)" % (txt.strip().splitlines() or ["no output"])[-1][:120],
                "is another program (GRC, an old flowgraph) using the SDR? power-cycle the SDR, then retry")
    except subprocess.TimeoutExpired:
        res("FAIL", "iio_info did not finish within 20 s", "power-cycle the SDR, check the cable")
    except Exception as e:
        res("WARN", "iio_info could not run: %s" % e)


def selftest():
    """the protocol code itself, on this PC's Python: keys, signatures, state files, and short simulated runs"""
    out("")
    out("Self-test of the protocol code on this Python (about 1 min)")
    sys.path.insert(0, HERE)
    try:
        import sdr_link as L
    except Exception as e:
        res("FAIL", "sdr_link.py cannot be loaded: %s: %s" % (type(e).__name__, e), "copy the folder again")
        return
    tmp = tempfile.mkdtemp(prefix="sdr_preflight_")
    try:
        st = L.FailoverStore(tmp, "X")
        key = st.private_key()
        st.set(term=3, orig="ab" * 32)
        st2 = L.FailoverStore(tmp, "X")
        same = L.key_fpr(L.pub_der_of(st2.private_key())) == L.key_fpr(L.pub_der_of(key))
        raw = L.make_hinf(key, [("A", "00" * 32)], time.time())
        d = L.check_hinf(raw)
        ok = same and st2.get("term") == 3 and d["succ"][0][0] == "A"
        res("OK" if ok else "FAIL", "RSA key saved and loaded again, signed succession list checked, state file "
            "written and read")
    except Exception as e:
        res("FAIL", "keys / state files: %s: %s" % (type(e).__name__, e))
        out(traceback.format_exc())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    try:
        import logging
        import netsim as N
        logging.getLogger("sdr_link").addHandler(logging.NullHandler())   # (the simulated stations' log lines)
        N._keys()
        for name, fn in (("basic link, 2 nodes", lambda: N.scenario_basic(seed=1)),
                         ("hub failover: takeover", lambda: N.scenario_fo_takeover(seed=51)),
                         ("hub failover: hand-back", lambda: N.scenario_fo_handback(seed=52)),
                         ("auto hub: listening turns and a move (v35)", lambda: N.scenario_ah_manual(seed=74)),
                         ("pilot SNR: measured, reported, shown (v36)", lambda: N.scenario_pi_report(seed=81)),
                         ("a node started 3 min after the hub joins (v37)", lambda: N.scenario_v37_late_auto(seed=103)),
                         ("a mode chosen by hand on the hub (v37)", lambda: N.scenario_v37_late_manual(seed=104)),
                         ("a node's receiver loses the hub's signal (v38)", lambda: N.scenario_v38_relock(seed=111))):
            buf = io.StringIO()
            t0 = time.time()
            with contextlib.redirect_stdout(buf):
                r = fn()
            fails = r.fails
            res("OK" if not fails else "FAIL", "simulated %s (%.0f s)%s" % (name, time.time() - t0,
                                                                         "" if not fails else ": %s" % fails[:2]),
                "send this report and the folder's sdr_link.py build to the person who maintains the code")
    except Exception as e:
        res("FAIL", "simulator: %s: %s" % (type(e).__name__, e))
        out(traceback.format_exc())


def check_pilot():
    """(v36) --pilot: the estimator run_station.py puts into every flowgraph copy - its numbers on this PC's numpy
    (the same self-test the flowgraph runs at start), and the copies of this PC's flowgraph (BPSK and QPSK)"""
    out("")
    out("Pilot estimator for --pilot (v36)")
    sys.path.insert(0, HERE)
    try:
        import run_station as RS
        ns = {}
        exec(compile(RS.PILOT_CODE, "pilot estimator", "exec"), ns)
        for bps, name in ((1, "BPSK"), (2, "QPSK")):
            t0 = time.time()
            note = ns['_pe_selftest']('11100001010110101110100010010011', 1, 64, bps)
            res("OK", "estimator self-test %s on this numpy: %s (%.2f s)" % (name, note, time.time() - t0))
    except Exception as e:
        res("FAIL", "pilot estimator self-test: %s: %s" % (type(e).__name__, e),
            "run without --pilot (nothing else depends on it) and send this report")
    try:
        import run_station as RS
        fg = RS.find_flowgraph()
        with open(fg, encoding="utf-8") as f:
            code = f.read()
        notes = []
        for bps in (1, 2):
            c = code
            if bps == 2:
                c, _n = RS.set_modulation(c, "qpsk")
                c, _n = RS.set_packet_len(c)               # (v38 protocol 8) as the launcher's QPSK copies
            c, _n = RS.fix_packet_sync(c)
            c, note = RS.add_pilot(c)
            notes.append(note.split(": ", 1)[-1])
        res("OK", "run_station.py adds the pilot estimator to %s (%s)" % (os.path.basename(fg), "; ".join(notes)))
    except Exception as e:
        res("FAIL", "the pilot estimator cannot be added to the flowgraph copy: %s: %s" % (type(e).__name__, e),
            "use the tranceiver.py that worked on 2026-10-08 (in this folder), or run without --pilot")


def check_packing():
    """(v38 protocol 8) the QPSK modes send 204-byte radio packets: can run_station.py set that length in this PC's
    flowgraph, does its packet sync find such packets (self-test), and does the app pack and unpack them?"""
    out("")
    out("Radio packets of the QPSK modes (v38: 4 chunks per 204-byte packet)")
    sys.path.insert(0, HERE)
    try:
        import run_station as RS
        import sdr_link as L
        if RS.PACK_LEN != L.PACK_LEN:
            raise RuntimeError("run_station.py packs %d bytes, sdr_link.py %d" % (RS.PACK_LEN, L.PACK_LEN))
        fg = RS.find_flowgraph()
        with open(fg, encoding="utf-8") as f:
            code = f.read()
        c, _n = RS.set_modulation(code, "qpsk")
        c, note = RS.set_packet_len(c)
        c, note2 = RS.fix_packet_sync(c)
        compile(c, "flowgraph copy", "exec")
        ns = {}
        exec(compile(RS.FIXED_SYNC_CODE, "packet sync", "exec"), ns)
        ns['_rs_selftest']('11100001010110101110100010010011', 1, L.PACK_LEN + 4)
        frames = [L.pack_frame(L.MAGIC_NODE, 0x1234, i, 9, 48 if i < 8 else 5, L.HUB_ID, 1, bytes([i]) * 48)
                  for i in range(9)]
        end = L.pack_frame(L.MAGIC_NODE, 0x99, L.MAC_END, L.TOTAL_MAC, 47, L.HUB_ID, 1, bytes(47))
        data, n = L.pack_burst(frames + [end, end], L.PACK_LEN)
        back = L.FrameParser(L.MAGIC_NODE).feed(data)
        if sorted(back) != sorted(frames + [end, end]) or len(data) != n * L.PACK_LEN:
            raise RuntimeError("packing and unpacking 9 chunks + 2 END frames did not give them back")
        res("OK", "QPSK copy of %s: %s; packet sync self-test with %d-byte packets passed; 9 chunks + 2 END frames "
            "packed into %d packets and back" % (os.path.basename(fg), note.split(" (")[0], L.PACK_LEN + 4, n))
    except Exception as e:
        res("FAIL", "QPSK radio packets: %s: %s" % (type(e).__name__, e),
            "start every PC with run_station.py ... --packing off (QPSK modes then send 60-byte packets), and send "
            "this report")


def check_quiet_window():
    """(v38) a restarted flowgraph opens its window behind the chat window: can run_station.py add that to this PC's
    flowgraph?"""
    out("")
    out("Flowgraph window after a restart (v38: opens behind the chat window)")
    sys.path.insert(0, HERE)
    try:
        import run_station as RS
        fg = RS.find_flowgraph()
        with open(fg, encoding="utf-8") as f:
            code = f.read()
        c = RS.quiet_show(code)
        ns = {}
        exec(compile(RS.QUIET_SHOW_CODE, "quiet window", "exec"), ns)
        res("OK", "%s: restarted flowgraph windows open behind the other windows" % os.path.basename(fg))
    except Exception as e:
        res("WARN", "flowgraph window: %s: %s" % (type(e).__name__, e),
            "harmless: after a mode change the flowgraph window may cover the chat window (click the chat window)")


def check_freq_control():
    """(v35) --auto-hub retunes the flowgraph through its XML-RPC control: does run_station.py's addition work with this
    PC's flowgraph, and do large frequencies pass XML-RPC on this Python?"""
    out("")
    out("Frequency control for --auto-hub (v35)")
    sys.path.insert(0, HERE)
    try:
        import run_station as RS
        fg = RS.find_flowgraph()
        with open(fg, encoding="utf-8") as f:
            code = f.read()
        grc = "    def set_rx_freq(self, rx_freq):" in code and "    def set_tx_freq(self, tx_freq):" in code and \
            "    def get_rx_freq(self):" in code and "    def get_tx_freq(self):" in code
        new = RS.add_gain_control(code, control=True)
        added = "def set_rx_freq(self, value):" in new and "_AgControl(self." in new
        res("OK" if grc and added else "FAIL", "run_station.py adds the frequency control to %s (%s)"
            % (os.path.basename(fg), "its GRC setters set_rx_freq / set_tx_freq are there" if grc else
               "it has no set_rx_freq / set_tx_freq"),
            "use the tranceiver.py that worked on 2026-10-08 (in this folder); never regenerate it from the .grc")
    except Exception as e:
        res("FAIL", "the flowgraph copy could not be prepared: %s: %s" % (type(e).__name__, e),
            "use the tranceiver.py that worked on 2026-10-08 (in this folder)")
    try:
        import threading
        from xmlrpc.server import SimpleXMLRPCServer
        import sdr_link as L

        class _Fg(object):
            def __init__(self):
                self.v = {'rx_freq': 3.4e9, 'tx_freq': 1.8e9, 'rx_gain': 50.0, 'rx_gain_mode': 'fast_attack'}

            def _dispatch(self, method, params):
                k = method[4:]
                if method.startswith('get_'):
                    return self.v[k]
                self.v[k] = params[0]
                return True
        srv = SimpleXMLRPCServer(('127.0.0.1', 0), allow_none=True, logRequests=False)
        fg = _Fg()
        srv.register_instance(fg)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        ctl = L.FlowgraphControl("http://127.0.0.1:%d" % srv.server_address[1])
        ctl.start()
        t_end = time.time() + 5.0
        while ctl.ok is not True and time.time() < t_end:
            time.sleep(0.05)
        ctl.set('rx_freq', 1.8e9)
        ctl.set('tx_freq', float(L.SNIFF_PARK_HZ))
        while time.time() < t_end and not (ctl.value('rx_freq') == 1.8e9 and ctl.value('tx_freq') == L.SNIFF_PARK_HZ):
            time.sleep(0.05)
        ok = fg.v['rx_freq'] == 1.8e9 and fg.v['tx_freq'] == float(L.SNIFF_PARK_HZ) and ctl.has('rx_freq')
        ctl.stop(forget=True)
        srv.shutdown()
        res("OK" if ok else "FAIL", "XML-RPC frequency control round trip (1.8 GHz / %.2f GHz set and confirmed)"
            % (L.SNIFF_PARK_HZ / 1e9), "send this report to the person who maintains the code")
    except Exception as e:
        res("FAIL", "XML-RPC frequency control: %s: %s" % (type(e).__name__, e))
        out(traceback.format_exc())


def app_test():
    """the real windows (hub.py, two file_whatsappRING3.py) with --failover against a simulated radio, on this PC's
    Python and libraries (rt_failover.py with RT_REAL=1): start, hand-over, take-back, hub crash, takeover, hand-back"""
    for script, what in (("rt_syspanel.py", "the system-message panel of the chat window (v39, under 1 min)"),
                         ("rt_failover.py", "--failover (3-5 min)"),
                         ("rt_autohub.py", "--failover --auto-hub (v35, about 6 min)"),
                         ("rt_pilot.py", "--adaptive-rate --pilot (v36, about 3 min)")):
        _app_test_one(script, what)


def _app_test_one(name, what):
    out("")
    out("Application test: the real windows with %s against a simulated radio (nothing is shown)" % what)
    script = os.path.join(HERE, name)
    if not os.path.isfile(script):
        res("FAIL", "%s is missing" % name, "copy the whole folder again")
        return
    busy = [p for p in (5555, 5556, 5557, 5558, 6555, 6556, 6557, 6558, 7555, 7556, 7557, 7558, 18080, 18081, 18082)
            if port_state(p) == 'busy']
    if busy:
        res("FAIL", "the application test needs ports %s, which are in use" % busy,
            "close every flowgraph / app window (Task Manager: end python.exe), then retry")
        return
    env = dict(os.environ, RT_REAL="1", PYTHONIOENCODING="utf-8")
    t0 = time.time()
    try:
        flags = 0x08000000 if sys.platform == "win32" else 0
        r = subprocess.run([sys.executable, "-u", script], cwd=HERE, env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=900, creationflags=flags)
        txt = r.stdout.decode("utf-8", errors="replace")
    except subprocess.TimeoutExpired as e:
        txt = (e.stdout or b"").decode("utf-8", errors="replace") + "\n(timed out after 900 s)"
    lines = [l for l in txt.splitlines() if l.startswith(("PASS", "FAIL", "RESULT", "[rt]", "Traceback"))
             or "Error" in l]
    for l in lines:
        out("         " + l[:200])
    ok = any(l.startswith("RESULT: ALL PASSED") for l in lines)
    res("OK" if ok else "FAIL", "application test %s %s (%.0f s)" % (name, "passed" if ok else "FAILED",
                                                                     time.time() - t0),
        "keep this report: the lines above say which step failed")
    if not ok:
        try:
            p = os.path.join(HERE, "logs", "preflight_app_test_%s_%s.txt" % (os.path.splitext(name)[0],
                                                                             time.strftime("%Y%m%d_%H%M%S")))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(txt)
            out("         (full output saved to %s)" % p)
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser(description="check a PC before a test with the SDRs")
    ap.add_argument("role", choices=("hub", "node"))
    ap.add_argument("--node", choices=("A", "B", "C", "D"), help="which node this PC is")
    ap.add_argument("--sdr-ip", default="192.168.1.10")
    ap.add_argument("--no-selftest", action="store_true", help="skip the simulated runs")
    ap.add_argument("--app-test", action="store_true",
                    help="also run the real windows with --failover, then --failover --auto-hub, then --pilot, against "
                         "a simulated radio (about 13 min; run it on one PC with no SDR session going on)")
    a = ap.parse_args()
    if a.role == "node" and not a.node:
        ap.error("node: give --node A (or B, C, D)")
    name = "hub" if a.role == "hub" else "node%s" % a.node
    out("preflight of %s on %s, %s" % (name, socket.gethostname(), time.strftime("%Y-%m-%d %H:%M:%S %Z")))
    out("(the PCs' clocks should agree within a few seconds - that makes the logs easier to compare)")
    out("")
    check_python()
    fp = check_files()
    check_ports()
    check_folder()
    check_state(a.role, a.node)
    check_sdr(a.sdr_ip)
    check_freq_control()
    check_packing()
    check_quiet_window()
    check_pilot()
    if not a.no_selftest:
        selftest()
    if a.app_test:
        app_test()
    fails = [t for s, t in RESULTS if s == "FAIL"]
    warns = [t for s, t in RESULTS if s == "WARN"]
    out("")
    if fails:
        out("NOT READY: %d problem(s) to fix first (FAIL lines above), %d warning(s)." % (len(fails), len(warns)))
    else:
        out("READY%s.  FOLDER FINGERPRINT %s - check it is the same on every PC." %
            (" (with %d warning(s) - read them)" % len(warns) if warns else "", fp))
        cmd = ("python run_station.py hub --auto-gain" if a.role == "hub"
               else "python run_station.py node --node %s" % a.node)
        out("Start with:  %s      (add the same --adaptive-rate --rates ... / --failover [--auto-hub] / --pilot on "
            "every PC)"
            % cmd)
    try:
        d = os.path.join(HERE, "logs")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "preflight_%s_%s.txt" % (name, time.strftime("%Y%m%d_%H%M%S")))
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(LINES) + "\n")
        print("(report saved to %s)" % p)
    except OSError:
        pass
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
