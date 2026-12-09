"""
run_station.py - start one station (hub or node) with full diagnostics.

It does, in one command:
  1. starts the flowgraph (the tranceiver.py that GRC generates from tranceiver23.grc) with the
     right frequencies for the role - no more editing the .grc on node PCs;
  2. records everything the flowgraph prints (IIO errors, O/U, crashes) with timestamps;
  3. pings the SDR every second and records drops / latency spikes;
  4. starts the app (hub.py or file_whatsappRING3.py) with its protocol log;
  5. restarts the flowgraph automatically if it crashes (e.g. after an SDR connection reset);
  6. when you close the app, zips all of it into  logs/diag_<station>_<time>.zip  - upload that file.

Usage (from this folder, with the same Python you use for GNU Radio):
    python run_station.py hub
    python run_station.py hub --auto-gain       (hub sets its RX gain per node)
    python run_station.py node --node A
Options:
    --sdr-ip 192.168.1.10      address of this PC's SDR (for the ping monitor)
    --band ism                 (v38) both links in the licence-exempt 2.4 GHz band (hub TX 2.4245 / RX 2.4775 GHz)
                               instead of the default 3.4 / 1.8 GHz; the SAME on every PC
    --tx-freq / --rx-freq      override the role defaults, e.g. to calibrate a node's offset
    --no-restart               do not restart a crashed flowgraph
    --auto-gain                            hub: RX gain chosen per node by the hub app (manual mode,
                                           starts at --rx-gain, default 50)
    --rx-gain-mode manual --rx-gain 45     fixed hub RX gain instead of the Pluto's automatic gain
    --tx-atten 20                          more TX attenuation (for a node close to the hub)
    --agc-max-gain 50 --agc-rate 1e-3      digital AGC settings
    --test                                 run linktest.py instead of the app (hub: --node = node to test)
    --samp-rate 192000                     (v26) speed: 48000 (as tested) .. 768000; the SAME on every PC
    --tx-buffer 16384 / --rx-buffer 16384  (v26) smaller Pluto buffers (less delay per burst at high rates)
    --frame-stats                          (v26) frames detected vs passing the CRC, every 10 s (link tests)
    --gr-sync                              (2026-10-13) use GNU Radio's own packet correlator instead of the
                                           fixed-length packet sync (only if the new one misbehaves)
    --rx-mf                                (v31) matched filter + Gardner timing in this PC's receiver
                                           (QPSK always has them in v31; for BPSK optional)
    --modulation qpsk                      (v28) QPSK: twice the speed at the same rate; the SAME on every PC
    --rate-policy careful                  (v38, hub) climb the ladder only on nearly loss-free links, as v37 did
                                           (default fast: climb whenever every node answers; the trial decides)
    --packing off                          (v38) QPSK modes in 60-byte radio packets instead of 4 chunks per 204-byte
                                           packet (the default); the SAME on every PC
    --adaptive-rate --rates 48000,96000,192000
                                           (v27) the hub switches the network between these rates; this
                                           launcher restarts the flowgraph at the new rate. On EVERY PC, same --rates
    --failover                             (v34) hub failover, on EVERY PC or on none: a node takes over when the
                                           hub fails (this launcher restarts its flowgraph with the hub's
                                           frequencies) and hands the network back when the hub returns; the hub
                                           starts on the node frequencies and listens first. docs/FAILOVER.md
    --auto-hub                             (v35) with --failover, on EVERY PC (the hub also --auto-gain): the
                                           network measures its links now and then (each station listens for
                                           ~10 s on the uplink frequency, no flowgraph restart) and moves the
                                           hub role to the best-placed station. docs/AUTOHUB.md
    --pilot-no-gate                        (v36) --pilot, but the SNR does not stop faster modes being tried
    --pilot                                (v36) on EVERY PC: every flowgraph copy measures the SNR of each frame
                                           it receives from the 64 bits every frame starts with (pilots) and,
                                           once the CRC passed, from the whole frame (ZMQ :5558); the app shows the
                                           SNR of every link, logs it, and with --adaptive-rate does not try a
                                           faster mode the SNR says cannot work. docs/PILOT.md
    --nodes A,B                            (v37) hub only: the nodes of this network. The hub looks for them every
                                           3 s (a node started late joins within seconds) and for the other
                                           letters only every 30 s
    any further options after  --  are passed to the app, e.g.   -- --slack 0.9 --lead 5

The flowgraph: the launcher runs the tranceiver.py in this folder (else the one in the v23 folder next to
it).  Use the tranceiver.py that worked on 2026-10-08 (also in v23_worked; station.log says whether it is
that one).  Do NOT regenerate it from tranceiver23.grc: that .grc was edited after the working
tranceiver.py was generated, and the edits (MMSE TX resampler, 20 MHz bandwidth) were never tested.
"""

import argparse
import datetime
import os
import subprocess
import sys
import threading
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
FG_FAULTS = ("unable to refill buffer", "unable to push buffer", "-10054", "-10053", "-10060")
FG_FREEZE = "requesting more input data"     # GNU Radio scheduler: a block waits for more than its buffer holds
SDR_SETTLE_S = 15.0         # (v38) SDR reachable again this long: a flowgraph started before is restarted once
FG_FAULT_WAIT = 8.0         # seconds a flowgraph may keep running after an SDR stream error


def _print(line):
    """print() that cannot fail on a console that lacks some character."""
    try:
        print(line, flush=True)
    except Exception:
        try:
            enc = getattr(sys.stdout, "encoding", None) or "ascii"
            print(line.encode(enc, errors="replace").decode(enc, errors="replace"), flush=True)
        except Exception:
            pass


_out = None


def say(line):
    """Print to this console without ever blocking the caller.  On Windows, clicking into a console window
    (QuickEdit) pauses its output; if the threads that read the flowgraph's and the app's output waited for
    the console, their pipes would fill up and the flowgraph would freeze."""
    global _out
    if _out is None:
        _print(line)
        return
    try:
        _out.put_nowait(line)
    except Exception:
        pass                                    # console stuck and queue full: drop (everything is in the logs)


def start_console():
    global _out
    import queue
    _out = queue.Queue(maxsize=5000)

    def run():
        while True:
            _print(_out.get())
    threading.Thread(target=run, name="console", daemon=True).start()
    if sys.platform == 'win32':
        try:                                    # switch QuickEdit off for this console (selection pauses output)
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.GetStdHandle(-10)           # STD_INPUT_HANDLE
            mode = ctypes.c_uint32()
            if k32.GetConsoleMode(h, ctypes.byref(mode)):
                k32.SetConsoleMode(h, (mode.value & ~0x0040) | 0x0080)   # -ENABLE_QUICK_EDIT_MODE, +EXTENDED_FLAGS
                import atexit
                atexit.register(k32.SetConsoleMode, h, mode.value)        # give the console its mode back
        except Exception:
            pass


def flush_console(timeout=3.0):
    t_end = time.time() + timeout
    while _out is not None and not _out.empty() and time.time() < t_end:
        time.sleep(0.05)
# (tx, rx) for each role.  (v38, 26 Nov) --band chooses the pair; the SAME on every PC.
BANDS = {
    # as run since October: hub TX 3.4 GHz (the lower edge of a 5G block) / RX 1.8 GHz (the LTE-1800 duplex gap,
    # 5 MHz below the mobile networks' 1805-1880 MHz downlink) - both inside mobile-network spectrum
    'mobile': {'hub': (3400000000, 1800000000), 'node': (1800000000, 3400000000)},
    # the licence-exempt 2.4 GHz band (2400-2483.5 MHz), in the gaps of the usual Wi-Fi channels: downlink (hub TX)
    # 2424.5 MHz between channels 1 and 6, uplink (hub RX) 2477.5 MHz above channel 11 - 53 MHz apart. A listening
    # turn of --auto-hub parks its TX at 2450 MHz (sdr_link.SNIFF_PARK_HZ), 25 MHz from both.
    'ism': {'hub': (2424500000, 2477500000), 'node': (2477500000, 2424500000)},
}
ROLE_FREQ = dict(BANDS['mobile'])          # main() switches it to --band


def band_text(band):
    hub_tx, hub_rx = BANDS[band]['hub']
    g = lambda hz: ("%.4f" % (hz / 1e9)).rstrip("0").rstrip(".")
    return "--band %s: hub TX %s GHz / RX %s GHz, nodes the other way round" % (band, g(hub_tx), g(hub_rx))


AUTO_GAIN_CODE = """
        # ---- added by run_station.py: signal level output (+ RX gain control for --auto-gain) ----
        # (a failure here only disables these extras; the flowgraph runs normally)
        _ag_done = []
        try:
            from gnuradio import blocks as _ag_blocks
            _ag_n = max(1, int(round(self.samp_rate * 0.005)))       # one mean-power value per 5 ms
            self._ag_mag2 = _ag_blocks.complex_to_mag_squared(1)
            self._ag_avg = _ag_blocks.moving_average_ff(_ag_n, 1.0 / _ag_n, 4000, 1)
            self._ag_keep = _ag_blocks.keep_one_in_n(gr.sizeof_float * 1, _ag_n)
            self._ag_pub = zeromq.pub_sink(gr.sizeof_float, 1, 'tcp://127.0.0.1:5557'@@PUBTAIL@@)
            for _ag_a, _ag_b in ((self.@@RESAMPLER@@, self._ag_mag2), (self._ag_mag2, self._ag_avg),
                                 (self._ag_avg, self._ag_keep), (self._ag_keep, self._ag_pub)):
                self.connect((_ag_a, 0), (_ag_b, 0))
                _ag_done.append((_ag_a, _ag_b))
            try:
                print("[run_station] level output on tcp://127.0.0.1:5557 (mean power per 5 ms)")
            except Exception:
                pass
        except Exception as _ag_e:
            for _ag_a, _ag_b in reversed(_ag_done):      # never leave a half-connected chain behind
                try:
                    self.disconnect((_ag_a, 0), (_ag_b, 0))
                except Exception:
                    pass
            try:
                print("[run_station] WARNING: could not add the level output: " + ascii(_ag_e))
            except Exception:
                pass
@@CONTROL@@"""

GAIN_CONTROL_CODE = """\
        try:
            import threading as _ag_threading
            from xmlrpc.server import SimpleXMLRPCServer as _AgServer

            class _AgControl(object):
                def __init__(self, src, gain, mode, tb=None):
                    self.src = src
                    self.gain = float(gain)
                    self.mode = str(mode)
                    self.tb = tb

                # (v35) frequencies, for the automatic hub choice's listening turns: the flowgraph's own (GRC)
                # setters, as its GUI would call them.  Floats: XML-RPC integers stop at 2^31 (1.8e9 is more).
                def get_rx_freq(self):
                    return float(self.tb.get_rx_freq())

                def set_rx_freq(self, value):
                    self.tb.set_rx_freq(int(round(float(value))))
                    return True

                def get_tx_freq(self):
                    return float(self.tb.get_tx_freq())

                def set_tx_freq(self, value):
                    self.tb.set_tx_freq(int(round(float(value))))
                    return True

                def get_rx_gain(self):
                    return self.gain

                def set_rx_gain(self, value):
                    self.src.set_gain(0, float(value))      # takes effect in manual mode only
                    self.gain = float(value)
                    return True

                def get_rx_gain_mode(self):
                    return self.mode

                def set_rx_gain_mode(self, mode):
                    mode = str(mode)
                    self.src.set_gain_mode(0, mode)
                    self.mode = mode
                    if mode == 'manual':
                        self.src.set_gain(0, self.gain)
                    return True

            self._ag_server = _AgServer(('127.0.0.1', 18080), allow_none=True, logRequests=False)
            self._ag_server.register_instance(_AgControl(self.@@SOURCE@@, @@GAIN@@, @@MODE@@, self))
            self._ag_thread = _ag_threading.Thread(target=self._ag_server.serve_forever)
            self._ag_thread.daemon = True
            self._ag_thread.start()
            print("[run_station] RX gain + frequency control on http://127.0.0.1:18080")
        except Exception as _ag_e:
            try:
                print("[run_station] WARNING: could not start the gain control: " + ascii(_ag_e))
            except Exception:
                pass
"""


VERSIONS_CODE = r"""
def _v(name, get):
    try:
        print('VERSION:%s %s' % (name, get()))
    except Exception as e:
        print('VERSION:%s not available (%s)' % (name, e.__class__.__name__))
import sys, platform
_v('python', lambda: sys.version.replace(chr(10), ' '))
_v('platform', platform.platform)
_v('gnuradio', lambda: __import__('gnuradio.gr', fromlist=['gr']).version())
_v('pyzmq', lambda: __import__('zmq').__version__ + ' (libzmq %s)' % __import__('zmq').zmq_version())
_v('PyQt5', lambda: __import__('PyQt5.QtCore', fromlist=['QtCore']).PYQT_VERSION_STR)
_v('cryptography', lambda: __import__('cryptography').__version__)
_v('numpy', lambda: __import__('numpy').__version__)
"""


def _run_quiet(cmd, timeout):
    """Output of a short diagnostic command (never raises)."""
    try:
        flags = 0x08000000 if sys.platform == 'win32' else 0       # no console window
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, creationflags=flags)
        return r.stdout.decode("utf-8", errors="replace")
    except Exception as e:
        return "(%s: %s)\n" % (" ".join(cmd), e)


def find_iio_info():
    import shutil
    for name in ("iio_info", "iio_info.exe"):
        p = shutil.which(name)
        if p:
            return p
    for d in (os.path.join(sys.prefix, "Library", "bin"), os.path.join(sys.prefix, "bin"),
              os.path.dirname(sys.executable)):
        for name in ("iio_info.exe", "iio_info"):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
    return None


SUMMARY_PATTERNS = [
    ("station.log", "flowgraph restarts", "restarting flowgraph"),
    ("station.log", "flowgraph exits", "FLOWGRAPH EXITED"),
    ("station.log", "SDR stream stopped (flowgraph ended by launcher)", "the SDR stream stopped"),
    ("station.log", "SDR not answering ping (episodes)", "NOT RESPONDING to ping"),
    ("station.log", "warnings / errors", "WARNING|ERROR|INTERNAL"),
    ("flowgraph.log", "IIO stream errors", "Unable to refill|Unable to push|10054|10053|10060"),
    ("flowgraph.log", "tracebacks", "Traceback"),
    ("protocol.log", "nodes/hub went offline", "is offline|Hub not heard"),
    ("protocol.log", "came online", "is online"),
    ("protocol.log", "polls that timed out", "timed out after"),
    ("protocol.log", "late replies", "late reply"),
    ("protocol.log", "no data / no frames alarms", "NO DATA|NO FRAMES"),
    ("protocol.log", "flowgraph stalled", "FLOWGRAPH-STALLED"),
    ("protocol.log", "dropped (late) polls", "dropped poll"),
    ("protocol.log", "internal errors", "Traceback|Internal"),
    ("protocol.log", "protocol engine stuck (watchdog)", "WATCHDOG: the protocol engine has not run"),
    ("flowgraph.log", "native crash dumps", "Fatal Python error|Windows fatal exception"),
    ("protocol.log", "user transfers started (text/audio/image/file)", r"TX-NEW \S+ (urg|txt|aud|img|fil) "),
    ("protocol.log", "transfers that failed", r"TX-END .*failed=[A-Z]"),
    ("protocol.log", "transfers cancelled", r"TX-CANCEL|RX-CANCEL"),
    ("protocol.log", "incoming transfers dropped (stopped arriving)", "RX-IDLE-DROP"),
    ("protocol.log", "transfers timed out", "TX-TIMEOUT"),
    ("station.log", "rate switches (flowgraph restarted at another rate)", "RATE-SWITCH .* stopping"),
    ("protocol.log", "rate switches announced by the hub", "RATE-ANNOUNCE [0-9]"),
    ("protocol.log", "rate switches cancelled (a node did not confirm)", "RATE-CANCEL"),
    ("protocol.log", "searches for the hub at other rates", "RATE-SCAN: hub not heard"),
    ("station.log", "flowgraph port still in use", "could not open its network port"),
    ("protocol.log", "auto hub: measurement rounds", "AUTOHUB round [0-9]+:"),
    ("protocol.log", "auto hub: listening turns of this station", "SNIFF listening turn #"),
    ("protocol.log", "auto hub: listening turns with a problem", r"SNIFF turn over .*\(problem"),
    ("protocol.log", "auto hub: decisions to move the hub role", "AUTOHUB decision: the hub role moves"),
    ("protocol.log", "auto hub: decisions to stay", "AUTOHUB decision: the hub stays"),
    ("protocol.log", "files saved", "FILE-SAVED"),
    ("protocol.log", "files with a wrong checksum", "FILE-SAVED .*MISMATCH"),
    ("flowgraph.log", "frame statistics lines (--frame-stats)", "frame stats"),
    ("flowgraph.log", "RX chain freezes (should be 0 with the fixed packet sync)", "requesting more input data"),
    ("flowgraph.log", "packet sync reports (frames found / damaged headers per minute)", "packet sync"),
    ("protocol.log", "rate held: reasons for not going up (RATE-HOLD)", "RATE-HOLD"),
    ("station.log", "(v34) role switches (flowgraph restarted with the other frequencies)", "ROLE-SWITCH .* stopping"),
    ("protocol.log", "(v34) takeovers (this node became the hub)", "FAILOVER TAKEOVER"),
    ("protocol.log", "(v34) hub changes seen", "FAILOVER hub change"),
    ("protocol.log", "(v34) role moves done (hand-back / hand-over)", "FAILOVER role move to .* done"),
    ("protocol.log", "(v34) redirects (two hubs at once)", "FAILOVER redirect"),
    ("protocol.log", "(v34) hubs refused (endorsement check)", "FAILOVER REFUSED"),
    ("protocol.log", "(v34) messages re-sent after a hub change", "FAILOVER re-sending"),
    ("protocol.log", "(v34) acting hub gave the role up (step down)", "FAILOVER step down"),
    ("protocol.log", "(v34) a new hub did not hear this node (went back)", "FAILOVER the hub run by .* has not heard"),
    ("protocol.log", "(v33) step-up trials started", "RATE-TRIAL .* started"),
    ("protocol.log", "(v33) step-up trials passed", "RATE-TRIAL .* passed"),
    ("protocol.log", "(v33) step-up trials failed (network went back)", "RATE-TRIAL .* FAILED"),
    ("protocol.log", "(v33) node went back by itself during a trial", "RATE-TRIAL: hub not heard"),
    ("flowgraph.log", "(v36) pilot estimator summaries (every 60 s)", r"pilot estimator \(60 s\)"),
    ("protocol.log", "(v36) pilot SNR reports (PILOT lines)", "PILOT "),
    ("protocol.log", "(v36) faster modes not tried: the SNR is too low", "RATE-HOLD .*predicted SNR"),
]


def find_flowgraph():
    """tranceiver.py next to this file; if it is not here, the one in the v23 folder next to this folder (where
    GRC generated it), else the newest one in another sibling folder or the parent folder - so a new version
    folder works without regenerating.  Only flowgraphs with the tx_freq/rx_freq parameters qualify."""
    def ok(f):
        try:
            with open(f, "r", encoding="utf-8", errors="replace") as fh:
                return "--tx-freq" in fh.read()
        except OSError:
            return False
    here = os.path.join(HERE, "tranceiver.py")
    good = os.path.join(HERE, KNOWN_GOOD_NAME)
    if os.path.exists(good) and _md5(good) == KNOWN_GOOD_MD5:
        # (v30) on 2026-10-13 node B ran a tranceiver.py generated from the edited .grc (MMSE resampler, 20 MHz):
        # the folder carries the one that worked under its own name, which GRC's Generate never overwrites
        if os.path.exists(here) and _md5(here) != KNOWN_GOOD_MD5:
            say("[station] NOTE: tranceiver.py in this folder is not the one that worked on 2026-10-08 (it was "
                "probably regenerated in GRC) - using %s instead. Use --flowgraph tranceiver.py to run it anyway."
                % KNOWN_GOOD_NAME)
        return good
    if os.path.exists(here):
        return here
    parent = os.path.dirname(HERE)
    pref = os.path.join(parent, "v23", "tranceiver.py")
    found = []
    try:
        for d in os.listdir(parent):
            f = os.path.join(parent, d, "tranceiver.py")
            if os.path.isfile(f) and ok(f):
                found.append((os.path.getmtime(f), f))
    except OSError:
        pass
    f = os.path.join(parent, "tranceiver.py")
    if os.path.isfile(f) and ok(f):
        found.append((os.path.getmtime(f) - 1e9, f))      # parent folder: last resort
    if os.path.isfile(pref) and ok(pref):
        chosen = pref
    elif found:
        chosen = max(found)[1]
    else:
        return here
    say("[station] tranceiver.py is not in this folder - using %s (copy it here to use another one)" % chosen)
    return chosen


FG_OPTIONS = ("tx_freq", "rx_freq", "rx_gain", "tx_atten", "agc_max_gain", "agc_rate")
KNOWN_GOOD_MD5 = "de54466203c0dc2d224023457a325bb6"      # the tranceiver.py that worked on 2026-10-08 (v23_worked)
KNOWN_GOOD_NAME = "tranceiver_v23_worked.py"      # (v30) the same file under a name GRC never writes


def _md5(path):
    import hashlib
    try:
        with open(path, "rb") as f:
            return hashlib.md5(f.read()).hexdigest()
    except OSError:
        return None


def describe_flowgraph(code, raw=None):
    """One line with what matters about a generated flowgraph, for station.log (which flowgraph really ran).
    raw: the file's bytes (the md5 is of the file as it is on disk)."""
    import hashlib
    import re

    def var(name):
        m = re.search(r"self\.%s = %s = ([^\n]+)" % (name, name), code)
        return m.group(1).strip() if m else "?"
    tx = "rational x%s" % (re.search(r"rational_resampler_xxx_1 = filter\.rational_resampler_ccc\(\s*interpolation=([^,]+)",
                                     code) or [None, "?"])[1] if "rational_resampler_xxx_1" in code else \
        ("MMSE resampler" if "mmse_resampler" in code else "?")
    bw = re.findall(r"iio_pluto_sink_0\.set_bandwidth\(([^)]+)\)", code)
    md5 = hashlib.md5(raw if raw is not None else code.encode("utf-8", "surrogateescape")).hexdigest()
    return ("%s, samp_rate %s, sps %s, usrp_rate %s, TX resampler %s, Pluto TX bandwidth %s, md5 %s%s"
            % ("QPSK" if flowgraph_bps(code) == 2 else "BPSK", var("samp_rate"), var("sps"), var("usrp_rate"), tx,
               bw[0] if bw else "?", md5,
               " (= the tranceiver.py that worked on 2026-10-08)" if md5 == KNOWN_GOOD_MD5 else ""))


def flowgraph_warnings(code):
    out = []
    if "mmse_resampler" in code and "rational_resampler_xxx_1" not in code:
        out.append("this tranceiver.py was generated from the edited tranceiver23.grc (MMSE TX resampler, 20 MHz "
                   "bandwidth). That version was never tested; the one that worked uses a x16 rational resampler and "
                   "200 kHz. Copy the tranceiver.py from the v23_worked folder here if anything misbehaves.")
    return out


RATES = (48000, 96000, 192000, 384000, 768000)      # baseband rates that divide the Pluto rate (768 kS/s)


# (v29) a mode is (rate, bits per symbol): 1 = BPSK, 2 = QPSK.  Same rules as sdr_link.py (kept here so the
# launcher does not depend on the app's modules).
def parse_mode(text, default_bps=1):
    t = str(text).strip().lower()
    bps = default_bps
    if t.endswith("q"):
        bps, t = 2, t[:-1]
    elif t.endswith("b"):
        bps, t = 1, t[:-1]
    r = int(float(t))
    if r not in RATES:
        raise ValueError("%s: the rate must be one of %s" % (text, ", ".join(str(x) for x in RATES)))
    return r, bps


def mode_text(m):
    return "%g kS/s%s" % (m[0] / 1000.0, " QPSK" if m[1] == 2 else "")


def mode_arg(m):
    return "%d%s" % (m[0], "q" if m[1] == 2 else "b")


def mode_ladder(modes):
    """(v33) BPSK first, QPSK last (same rule as sdr_link.mode_ladder): every BPSK mode by speed, then only the
    QPSK modes faster than the fastest BPSK mode"""
    ms = set(modes)
    bpsk = sorted((m for m in ms if m[1] == 1), key=lambda m: m[0] * m[1])
    top = bpsk[-1][0] if bpsk else 0
    qpsk = sorted((m for m in ms if m[1] == 2 and m[0] * 2 > top), key=lambda m: m[0] * m[1])
    return bpsk + qpsk


def _num(code, name):
    import re
    m = re.search(r"^ {8}self\.%s = %s = ([0-9.eE+-]+)[ \t]*$" % (name, name), code, re.M)
    return float(m.group(1)) if m else None


def _fmt(x):
    return repr(int(x)) if float(x).is_integer() else repr(float(x))


def retune_flowgraph(code, rate=None, tx_buffer=None, rx_buffer=None):
    """(v26) Switch a GRC-generated tranceiver to another baseband rate and/or Pluto buffer sizes.
    Everything in the receive chain is per-sample (FLL, symbol sync, Costas, AGC) and follows samp_rate by
    itself; what GRC wrote as fixed numbers is patched here:
      - samp_rate itself (the RX resampler decimation is usrp_rate/samp_rate already),
      - the TX resampler's interpolation (a fixed 16 in the tranceiver.py that worked),
      - the TX low-pass filter (fixed 20 kHz / 2 kHz at 48 kS/s): scaled with the rate,
      - the Pluto TX bandwidth (200 kHz): raised to 1.6 x the occupied bandwidth when that is more.
    Returns (code, notes).  Raises RuntimeError when the flowgraph cannot be switched safely - better no start
    than a station that transmits at the wrong speed."""
    import math
    import re
    notes = []
    snk = re.search(r"^ {8}self\.(\w+) = iio\.(?:fmcomms2|pluto)_sink\w*\(([^\n]*)\)[ \t]*$", code, re.M)
    src = re.search(r"^ {8}self\.(\w+) = iio\.(?:fmcomms2|pluto)_source\w*\(([^\n]*)\)[ \t]*$", code, re.M)
    if not snk or not src:
        raise RuntimeError("no Pluto source / sink found in the flowgraph")
    sink, source = snk.group(1), src.group(1)
    if rate is not None:
        old = _num(code, "samp_rate")
        usrp = _num(code, "usrp_rate")
        if old is None or usrp is None:
            raise RuntimeError("the flowgraph has no plain-number samp_rate / usrp_rate variables")
        if rate > usrp or usrp % rate:
            raise RuntimeError("samp_rate %d does not divide the Pluto rate %d" % (rate, usrp))
        if rate != old:
            k_old, k_new = int(round(usrp / old)), int(round(usrp / rate))
            m = re.search(r"^( {8}self\.samp_rate = samp_rate = )([0-9.eE+-]+)", code, re.M)
            code = code[:m.start(2)] + _fmt(rate) + code[m.end(2):]
            notes.append("samp_rate %s -> %s" % (_fmt(old), _fmt(rate)))
            # transmit resampler: the block that feeds the Pluto sink
            feeders = re.findall(r"self\.connect\(\(self\.(\w+), 0\), \(self\.%s, 0\)\)" % re.escape(sink), code)
            done = False
            for f in feeders:
                d = re.search(r"^ {8}self\.%s = filter\.rational_resampler_\w+\(\s*interpolation=([^,]+),"
                              r"\s*decimation=([^,]+)," % re.escape(f), code, re.M)
                if d:
                    interp, decim = d.group(1).strip(), d.group(2).strip()
                    if "samp_rate" in interp or "samp_rate" in decim:
                        notes.append("TX resampler %s follows samp_rate by itself (%s / %s)" % (f, interp, decim))
                        done = True
                    elif interp.isdigit() and decim == "1" and int(interp) == k_old:
                        code = code[:d.start(1)] + str(k_new) + code[d.end(1):]
                        notes.append("TX resampler %s: interpolation %s -> %d" % (f, interp, k_new))
                        done = True
                    else:
                        raise RuntimeError("TX resampler %s has interpolation %s / decimation %s - expected %d / 1"
                                           % (f, interp, decim, k_old))
                    continue
                d = re.search(r"^ {8}self\.%s = filter\.mmse_resampler_\w+\(([^\n]*)\)" % re.escape(f), code, re.M)
                if d and "samp_rate" in d.group(1):
                    notes.append("TX resampler %s (MMSE) follows samp_rate by itself" % f)
                    done = True
            if not done:
                raise RuntimeError("could not find the TX resampler that feeds %s (it is fed by: %s)"
                                   % (sink, ", ".join(feeders) or "nothing"))
            # receive resampler: decimation must follow samp_rate
            fed = re.findall(r"self\.connect\(\(self\.%s, 0\), \(self\.(\w+), 0\)\)" % re.escape(source), code)
            ok_rx = False
            for f in fed:
                d = re.search(r"^ {8}self\.%s = filter\.rational_resampler_\w+\(\s*interpolation=([^,]+),"
                              r"\s*decimation=([^,]+)," % re.escape(f), code, re.M)
                if not d:
                    continue
                interp, decim = d.group(1).strip(), d.group(2).strip()
                if "samp_rate" in decim or "samp_rate" in interp:
                    ok_rx = True
                elif decim.isdigit() and interp == "1" and int(decim) == k_old:
                    code = code[:d.start(2)] + str(k_new) + code[d.end(2):]
                    notes.append("RX resampler %s: decimation %s -> %d" % (f, decim, k_new))
                    ok_rx = True
            if not ok_rx:
                raise RuntimeError("could not find the RX resampler after %s" % source)
            # low-pass filters designed with fixed numbers at samp_rate (the TX filter): scale them
            scale = rate / old
            pat = r"firdes\.low_pass\(([^,()]+), (self\.)?samp_rate, ([0-9.eE+-]+), ([0-9.eE+-]+),"

            def lp(mm):
                return "firdes.low_pass(%s, %ssamp_rate, %s, %s," % (mm.group(1), mm.group(2) or "",
                                                                    _fmt(float(mm.group(3)) * scale),
                                                                    _fmt(float(mm.group(4)) * scale))
            first = re.search(pat, code)
            code, n = re.subn(pat, lp, code)
            if n:
                c, w = float(first.group(3)) * scale, float(first.group(4)) * scale
                if c + w / 2 >= rate / 2:
                    raise RuntimeError("the scaled low-pass (%.0f Hz + %.0f Hz) does not fit below %.0f Hz"
                                       % (c, w / 2, rate / 2))
                notes.append("low-pass cutoff %s -> %s Hz, transition %s -> %s Hz (%d place%s)"
                             % (first.group(3), _fmt(c), first.group(4), _fmt(w), n, "s" if n > 1 else ""))
            elif "firdes.low_pass(" in code:
                notes.append("WARNING: a low-pass filter with a design that is not plain numbers was left as it is")
            # Pluto TX bandwidth (analog filter): at least 1.6 x the occupied bandwidth
            sps, ebw = _num(code, "sps") or 4, _num(code, "excess_bw") or 0.35
            need = int(math.ceil(rate / sps * (1 + ebw) * 1.6 / 10000.0) * 10000)
            b = re.search(r"^( {8}self\.%s\.set_bandwidth\()([0-9]+)\)" % re.escape(sink), code, re.M)
            if b and int(b.group(2)) < need:
                code = code[:b.start(2)] + str(need) + code[b.end(2):]
                notes.append("Pluto TX bandwidth %s -> %d Hz (signal %.0f kHz wide)"
                             % (b.group(2), need, rate / sps * (1 + ebw) / 1e3))
    for which, m, val in (("TX", snk, tx_buffer), ("RX", src, rx_buffer)):
        if not val:
            continue
        args = m.group(2)
        a = re.match(r"(.*?\[True, True\], )([0-9]+)(.*)$", args)
        if not a:
            raise RuntimeError("could not find the %s buffer size in: %s" % (which, args))
        new_args = a.group(1) + str(int(val)) + a.group(3)
        code = code.replace(m.group(0), m.group(0).replace(args, new_args), 1)
        notes.append("Pluto %s buffer %s -> %d samples" % (which, a.group(2), int(val)))
    compile(code, "flowgraph", "exec")
    return code, notes


QPSK_MAP = "[0, 1, 3, 2]"        # inverse of GNU Radio's DQPSK pre-differential (Gray) code [0, 1, 3, 2]


def set_modulation(code, mod):
    """(v28) Switch the GRC-generated BPSK tranceiver to differential QPSK, the way GNU Radio's own generic_mod /
    generic_demod pair does it (checked against the 3.10.12 sources and a bit-exact model):
      - the constellation variable (it feeds the modulator and the decoder): constellation_bpsk ->
        constellation_dqpsk (GR's differential QPSK: Gray code before the differential encoder, points in phase
        order, so the receiver's 4-fold phase ambiguity cancels in the differential decoder);
      - the symbol sync's slicer: BPSK -> DQPSK (Mueller & Muller stays: with a 4-point slicer it works at any
        carrier phase);
      - Costas loop order 2 -> 4; differential decoder modulus 2 -> 4; symbol map [0,1] -> [0, 1, 3, 2];
      - a new 2-bit unpacker between the symbol map and the access-code correlator.
    Everything else (frame format, CRC, filters, rates, gain) stays.  Returns (code, notes); raises RuntimeError
    when a patch point is not exactly as expected - better no start than a station that cannot decode."""
    import re
    if mod in (None, "bpsk"):
        return code, []
    if mod != "qpsk":
        raise RuntimeError("unknown modulation %r" % mod)
    notes = []

    def one(pattern, repl, what):
        found = re.findall(pattern, code, re.M)
        if len(found) != 1:
            raise RuntimeError("%s: expected exactly one place, found %d" % (what, len(found)))
        return re.sub(pattern, repl, code, count=1, flags=re.M)

    m = re.findall(r"^ {8}self\.(\w+) = (\w+) = digital\.constellation_bpsk\(\)\.base\(\)[ \t]*$", code, re.M)
    if len(m) != 1 or m[0][0] != m[0][1]:
        raise RuntimeError("could not find the BPSK constellation variable (found %s)" % (m,))
    var = m[0][0]
    if not re.search(r"digital\.generic_mod\(\s*constellation=%s," % re.escape(var), code):
        raise RuntimeError("the modulator does not use the constellation variable %r" % var)
    if not re.search(r"digital\.constellation_decoder_cb\(%s\)" % re.escape(var), code):
        raise RuntimeError("the decoder does not use the constellation variable %r" % var)
    code = one(r"^( {8}self\.%s = %s = )digital\.constellation_bpsk\(\)\.base\(\)" % (var, var),
               r"\1digital.constellation_dqpsk().base()", "constellation variable")
    notes.append("constellation %s: BPSK -> DQPSK (modulator and decoder)" % var)
    ss = re.findall(r"^ {8}self\.(\w+) = digital\.symbol_sync_cc\(", code, re.M)
    if len(ss) != 1:
        raise RuntimeError("expected one symbol_sync_cc block, found %d" % len(ss))
    start = code.index("self.%s = digital.symbol_sync_cc(" % ss[0])
    end = code.index("\n\n", start) if "\n\n" in code[start:] else len(code)
    block = code[start:end]
    if block.count("digital.constellation_bpsk().base()") != 1:
        raise RuntimeError("the symbol sync block has no BPSK slicer to replace")
    code = code[:start] + block.replace("digital.constellation_bpsk().base()",
                                        "digital.constellation_dqpsk().base()") + code[end:]
    notes.append("symbol sync %s: slicer BPSK -> DQPSK" % ss[0])
    code = one(r"(digital\.costas_loop_cc\([^,()]+, )2(, (?:False|True)\))", r"\g<1>4\2", "Costas loop order")
    notes.append("Costas loop order 2 -> 4")
    code = one(r"(digital\.diff_decoder_bb\()2(, digital\.DIFF_DIFFERENTIAL\))", r"\g<1>4\2",
               "differential decoder modulus")
    notes.append("differential decoder modulus 2 -> 4")
    mp = re.findall(r"^ {8}self\.(\w+) = digital\.map_bb\(\[\s*0\s*,\s*1\s*\]\)[ \t]*$", code, re.M)
    if len(mp) != 1:
        raise RuntimeError("expected one symbol map [0,1], found %d" % len(mp))
    mapname = mp[0]
    code = one(r"^( {8}self\.%s = digital\.map_bb\()\[\s*0\s*,\s*1\s*\](\))" % mapname, r"\g<1>%s\2" % QPSK_MAP,
               "symbol map")
    notes.append("symbol map %s: [0,1] -> %s" % (mapname, QPSK_MAP))
    corr = re.findall(r"^ {8}self\.(\w+) = digital\.correlate_access_code_\w+\(", code, re.M)
    if len(corr) != 1:
        raise RuntimeError("expected one access-code correlator, found %d" % len(corr))
    if not re.search(r"self\.connect\(\(self\.%s, 0\), \(self\.%s, 0\)\)" % (mapname, corr[0]), code):
        raise RuntimeError("the symbol map %s does not feed the correlator %s" % (mapname, corr[0]))
    # the 2-bit unpacker: defined right after the map, and every connection from the map now starts at it
    line = re.search(r"^ {8}self\.%s = digital\.map_bb\([^\n]*\n" % mapname, code, re.M)
    code = code[:line.end()] + "        self._qpsk_unpack = blocks.unpack_k_bits_bb(2)\n" + code[line.end():]
    code, n = re.subn(r"self\.connect\(\(self\.%s, 0\), " % mapname, "self.connect((self._qpsk_unpack, 0), ", code)
    first = re.search(r"^ {8}self\.connect\(\(self\._qpsk_unpack, 0\)", code, re.M)
    code = code[:first.start()] + "        self.connect((self.%s, 0), (self._qpsk_unpack, 0))\n" % mapname + \
        code[first.start():]
    notes.append("2-bit unpacker added after %s (%d connection%s moved to it)" % (mapname, n, "s" if n > 1 else ""))
    if "from gnuradio import blocks" not in code:
        raise RuntimeError("the flowgraph does not import gnuradio.blocks")
    code, more = qpsk_costas_first(code)
    notes += more
    compile(code, "flowgraph", "exec")
    return code, notes


PACK_LEN = 204          # (v38 protocol 8) = sdr_link.PACK_LEN: the radio packet of the QPSK modes (4 chunks, 1 header)


def set_packet_len(code, nbytes=PACK_LEN):
    """(v38 protocol 8) The QPSK copies send radio packets of `nbytes` bytes instead of 60: the transmitter's
    stream_to_tagged_stream cuts the byte stream from the app into packets of that length (CRC and header follow from
    the tag).  The fixed-length packet sync and the pilot estimator read the length from this line, so they follow.
    Raises RuntimeError if the line is not there exactly once."""
    import re
    pat = r"(blocks\.stream_to_tagged_stream\(gr\.sizeof_char, 1, )([0-9]+)(, [\"']packet_len[\"']\))"
    found = re.findall(pat, code)
    if len(found) != 1:
        raise RuntimeError("expected one stream_to_tagged_stream(..., packet_len), found %d" % len(found))
    if int(found[0][1]) == nbytes:
        return code, "radio packets of %d bytes (already)" % nbytes
    old = int(found[0][1])
    code = re.sub(pat, lambda m: "%s%d%s" % (m.group(1), nbytes, m.group(3)), code)
    compile(code, "flowgraph", "exec")
    return code, "radio packets of %d bytes instead of %d (v38: up to 4 chunks under one header and one CRC)" % (
        nbytes, old)


QUIET_SHOW_CODE = '''
# ---- run_station.py (v38): restarted flowgraph windows open behind ----
def _rs_show(tb):
    """A flowgraph the launcher restarts (mode change, role change, a fault) opens behind the other windows and does
    not take the focus, so it does not cover the chat window.  The first start shows the window as GRC does."""
    import os as _os
    import sys as _sys
    if _os.environ.get("RS_FG_BEHIND") != "1" or _sys.platform != "win32":
        tb.show()
        return
    try:
        import ctypes as _ct
        from PyQt5 import QtCore as _QtCore
        tb.setAttribute(_QtCore.Qt.WA_ShowWithoutActivating, True)
        _u = _ct.windll.user32
        _u.SetWindowPos.argtypes = [_ct.c_void_p, _ct.c_void_p, _ct.c_int, _ct.c_int, _ct.c_int, _ct.c_int,
                                    _ct.c_uint]
        _hwnd = _ct.c_void_p(int(tb.winId()))
        _flags = 0x0001 | 0x0002 | 0x0010                   # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
        _u.SetWindowPos(_hwnd, _ct.c_void_p(1), 0, 0, 0, 0, _flags)       # HWND_BOTTOM: behind every window
        tb.show()
        _u.SetWindowPos(_hwnd, _ct.c_void_p(1), 0, 0, 0, 0, _flags)
        print("[run_station] flowgraph window opened behind the other windows")
    except Exception as _e:
        print("[run_station] WARNING: could not open the flowgraph window behind the others: " + ascii(_e))
        if not tb.isVisible():
            tb.show()


'''


def quiet_show(code):
    """(v38) the copy's main() shows the window through _rs_show (see QUIET_SHOW_CODE).  Raises RuntimeError if
    main() has no plain 'tb.show()'."""
    import re
    if "def _rs_show(tb):" in code:
        return code
    m = re.search(r"^def main\(", code, re.M)
    shows = list(re.finditer(r"^    tb\.show\(\)[ \t]*$", code, re.M))
    shows = [x for x in shows if m and x.start() > m.start()]
    if not m or len(shows) != 1:
        raise RuntimeError("no single 'tb.show()' in the flowgraph's main()")
    x = shows[0]
    code = code[:x.start()] + "    _rs_show(tb)" + code[x.end():]
    m = re.search(r"^def main\(", code, re.M)
    code = code[:m.start()] + QUIET_SHOW_CODE.lstrip("\n") + code[m.start():]
    compile(code, "flowgraph", "exec")
    return code


def qpsk_costas_first(code):
    """(v32) QPSK receiver: a second Costas loop (order 4) BEFORE the symbol sync, so the Mueller & Muller timing
    detector - the one that works on the SDRs with BPSK - sees a carrier-phase-corrected signal.  Without it its QPSK
    decisions are coin flips whenever the carrier phase is near 45 degrees (v28/v29: QPSK could not work).
    v31's matched filter + Gardner detector decoded nothing on the hardware on 2026-10-15 (even at -7 dBFS) and is
    not used.  Modelled (GNU Radio's TED formula and loop gains, the flowgraph's settings, random phase, CFO, clock
    offset, weak amplitudes): QPSK clean from about 12 dB per sample, like BPSK today.  The Costas loop after the
    symbol sync stays and removes what is left.  Only block types the flowgraph already runs are used."""
    import re
    notes = []
    ss = re.findall(r"^ {8}self\.(\w+) = digital\.symbol_sync_cc\(", code, re.M)
    fll = re.findall(r"^ {8}self\.(\w+) = digital\.fll_band_edge_cc\(", code, re.M)
    if len(ss) != 1 or len(fll) != 1:
        raise RuntimeError("expected one symbol sync and one FLL, found %d / %d" % (len(ss), len(fll)))
    edge = "        self.connect((self.%s, 0), (self.%s, 0))\n" % (fll[0], ss[0])
    if code.count(edge) != 1:
        raise RuntimeError("the FLL %s does not feed the symbol sync %s" % (fll[0], ss[0]))
    for v in ("sps", "phase_bw"):
        if not re.search(r"^ {8}self\.%s = %s = " % (v, v), code, re.M):
            raise RuntimeError("no %s variable for the carrier pre-correction" % v)
    code = code.replace(edge,
        "        self._qpsk_costas_pre = digital.costas_loop_cc(phase_bw / sps, 4, False)\n"
        "        self.connect((self.%s, 0), (self._qpsk_costas_pre, 0))\n"
        "        self.connect((self._qpsk_costas_pre, 0), (self.%s, 0))\n" % (fll[0], ss[0]))
    notes.append("QPSK carrier pre-correction: Costas loop (order 4, bw phase_bw/sps) between %s and %s" % (fll[0], ss[0]))
    compile(code, "flowgraph", "exec")
    return code, notes


def improve_rx(code):
    """(v31) The receiver generated from the .grc takes the raw samples into a decision-directed Mueller & Muller
    symbol sync that runs BEFORE the Costas loop, i.e. on a signal with an arbitrary carrier phase, and has no
    matched filter.  Modelled sample by sample with GNU Radio's own TED formulas (gr-digital
    timing_error_detector.cc) and the flowgraph's loop settings (bw 0.0628, damping 1, ted gain 1, sps 4):
      - QPSK: whenever the carrier phase is near 45 degrees the slicer decisions are coin flips and the timing loop
        locks at the wrong point - about 2 of 3 symbols wrong at ANY signal level, with or without a matched filter.
        This is why QPSK did not work.
      - BPSK has the same weak spot only within ~0.15 rad of 90 degrees: averaged over carrier phases 8 % symbol
        errors at 8 dB per sample, clean from about 10 dB.
    The fix is the textbook receiver: a matched filter (root raised cosine, the transmitter's own pulse) between the
    FLL and the symbol sync, and the Gardner timing error detector, which uses no decisions and so does not care
    about the carrier phase.  Modelled with GNU Radio's clock_tracking_loop gains (alpha 0.118, beta 0.0037): BPSK
    clean from about 4 dB per sample, QPSK from 6 dB, also with 4x the residual frequency offset and 100 ppm clock
    offset; locked within 400 symbols (less than the lead-in).  Everything else (loop bandwidth, interpolator, Costas, decoder) stays.
    The matched filter taps are scaled so the symbols keep the amplitude the AGC set.  Returns (code, notes);
    raises RuntimeError when a patch point is not exactly as expected."""
    import re
    notes = []
    ss = re.findall(r"^ {8}self\.(\w+) = digital\.symbol_sync_cc\(", code, re.M)
    if len(ss) != 1:
        raise RuntimeError("expected one symbol_sync_cc block, found %d" % len(ss))
    start = code.index("self.%s = digital.symbol_sync_cc(" % ss[0])
    end = code.index("\n\n", start) if "\n\n" in code[start:] else len(code)
    block = code[start:end]
    if block.count("digital.TED_MUELLER_AND_MULLER") != 1:
        raise RuntimeError("the symbol sync %s does not use the Mueller & Muller detector" % ss[0])
    code = code[:start] + block.replace("digital.TED_MUELLER_AND_MULLER", "digital.TED_GARDNER") + code[end:]
    notes.append("symbol sync %s: timing detector Mueller & Muller -> Gardner (works at any carrier phase)" % ss[0])
    fll = re.findall(r"^ {8}self\.(\w+) = digital\.fll_band_edge_cc\(", code, re.M)
    if len(fll) != 1:
        raise RuntimeError("expected one FLL (fll_band_edge_cc), found %d" % len(fll))
    edge = "        self.connect((self.%s, 0), (self.%s, 0))\n" % (fll[0], ss[0])
    if code.count(edge) != 1:
        raise RuntimeError("the FLL %s does not feed the symbol sync %s" % (fll[0], ss[0]))
    for v in ("sps", "excess_bw"):
        if not re.search(r"^ {8}self\.%s = %s = " % (v, v), code, re.M):
            raise RuntimeError("no %s variable for the matched filter" % v)
    if "from gnuradio import filter" not in code or "from gnuradio.filter import firdes" not in code:
        raise RuntimeError("the flowgraph does not import gnuradio.filter / firdes")
    code = code.replace(edge,
        "        _qmf = firdes.root_raised_cosine(1.0, sps, 1.0, excess_bw, 11 * sps + 1)\n"
        "        _qmf_n = (sum(x * x for x in _qmf) * sps) ** 0.5\n"
        "        self._qpsk_mf = filter.fir_filter_ccf(1, [x / _qmf_n for x in _qmf])\n"
        "        self.connect((self.%s, 0), (self._qpsk_mf, 0))\n"
        "        self.connect((self._qpsk_mf, 0), (self.%s, 0))\n" % (fll[0], ss[0]))
    notes.append("matched filter (root raised cosine, 45 taps) added between %s and %s" % (fll[0], ss[0]))
    compile(code, "flowgraph", "exec")
    return code, notes


def flowgraph_bps(code):
    """(v28) 2 if the flowgraph modulates QPSK, else 1"""
    return 2 if "digital.constellation_dqpsk()" in code or "digital.constellation_qpsk()" in code else 1


FRAME_STATS_CODE = """
        # ---- frame statistics (run_station.py --frame-stats): frames detected vs frames that passed the CRC ----
        try:
            import numpy as _fs_np
            import pmt as _fs_pmt
            import threading as _fs_threading
            import time as _fs_time

            class _FsCount(gr.sync_block):
                def __init__(self):
                    gr.sync_block.__init__(self, name="rs_frame_count", in_sig=[_fs_np.uint8], out_sig=None)
                    self.key = _fs_pmt.intern("packet_len")
                    self.n = 0

                def work(self, input_items, output_items):
                    n = len(input_items[0])
                    try:
                        self.n += len(self.get_tags_in_window(0, 0, n, self.key))
                    except Exception:
                        pass
                    return n

            self._fs_hits = _FsCount()
            self._fs_good = _FsCount()
            self.connect((self.@@CORR@@, 0), (self._fs_hits, 0))
            self.connect((self.@@CRC@@, 0), (self._fs_good, 0))

            def _fs_report(hits=self._fs_hits, good=self._fs_good):
                last = (0, 0)
                while True:
                    _fs_time.sleep(10.0)
                    h, g = hits.n, good.n
                    dh, dg = h - last[0], g - last[1]
                    last = (h, g)
                    print("[run_station] frame stats (10 s): %d detected, %d passed CRC, %d failed CRC (%.1f%%)"
                          % (dh, dg, max(0, dh - dg), 100.0 * max(0, dh - dg) / dh if dh else 0.0), flush=True)
            _fs_thread = _fs_threading.Thread(target=_fs_report)
            _fs_thread.daemon = True
            _fs_thread.start()
            print("[run_station] frame statistics on (every 10 s)")
        except Exception as _fs_e:
            try:
                print("[run_station] WARNING: could not add the frame statistics: " + ascii(_fs_e))
            except Exception:
                pass
"""


def fg_init_end(code):
    """(v30) Where the flowgraph class's __init__ ends (insertion point for the launcher's additions), or None.
    It must be the top_block class's own __init__: since the packet sync block sits in front of that class, the first
    __init__ in the file is no longer the flowgraph's (v27 of 2026-10-13 got this wrong)."""
    import re
    cls = re.search(r"^class \w+\(gr\.top_block", code, re.M)
    if not cls:
        return None
    init = re.search(r"^    def __init__\(self", code[cls.end():], re.M)
    if not init:
        return None
    start = cls.end() + init.end()
    end = re.search(r"^    def (?!__init__)", code[start:], re.M)
    return start + end.start() if end else None


def add_frame_stats(code):
    """(v26, --frame-stats) Count frames whose access code and header were detected, and frames that then passed the
    CRC: the difference is frames corrupted on the air - the receiver-side quality figure for choosing a rate."""
    import re
    corr = re.search(r"^ {8}self\.(\w+) = digital\.correlate_access_code_\w+\(", code, re.M)
    crcs = re.findall(r"^ {8}self\.(\w+) = digital\.crc32_bb\(True,", code, re.M)
    pub = re.search(r"^ {8}self\.(\w+) = zeromq\.pub_sink\([^\n]*5556", code, re.M)
    crc = None
    for c in crcs:
        if pub and re.search(r"self\.connect\(\(self\.%s, 0\), \(self\.%s, 0\)\)" % (c, pub.group(1)), code):
            crc = c
    if not corr or not crc:
        raise RuntimeError("frame statistics: correlate block or CRC check before the ZMQ output not found")
    if "from gnuradio import gr" not in code:
        raise RuntimeError("frame statistics: the flowgraph does not import gnuradio.gr")
    pos = fg_init_end(code)
    if pos is None:
        raise RuntimeError("frame statistics: end of __init__ not found")
    add = FRAME_STATS_CODE.replace("@@CORR@@", corr.group(1)).replace("@@CRC@@", crc)
    code = code[:pos].rstrip("\n") + "\n" + add + "\n" + code[pos:]
    compile(code, "flowgraph", "exec")
    return code


def proc_cpu_seconds(proc):
    """CPU time (user + system, seconds) used so far by a child process, or None."""
    if proc is None:
        return None
    try:
        import psutil
        t = psutil.Process(proc.pid).cpu_times()
        return t.user + t.system
    except Exception:
        pass
    if sys.platform == 'win32':
        try:
            import ctypes
            from ctypes import wintypes
            c, e, k, u = (wintypes.FILETIME() for _ in range(4))
            if ctypes.windll.kernel32.GetProcessTimes(wintypes.HANDLE(int(proc._handle)), ctypes.byref(c),
                                                      ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                return (((k.dwHighDateTime << 32) | k.dwLowDateTime) + ((u.dwHighDateTime << 32) | u.dwLowDateTime)) / 1e7
        except Exception:
            return None
        return None
    try:
        with open("/proc/%d/stat" % proc.pid) as f:
            parts = f.read().rsplit(")", 1)[1].split()
        return (int(parts[11]) + int(parts[12])) / float(os.sysconf("SC_CLK_TCK"))
    except Exception:
        return None


FIXED_SYNC_CODE = '''
# ---- run_station.py packet sync: fixed-length frames (replaces digital.correlate_access_code_bb_ts) ----
# GNU Radio's correlate_access_code_bb_ts takes the packet length from any header whose two 16-bit copies match.
# A damaged header that still matches gives a wrong length: up to 8191 bytes the receiver is deaf for that many bits,
# above that repack_bits_bb waits forever for a packet that cannot fit its buffer ("requesting more input data
# than we can provide") and the whole RX chain freezes (seen 2026-10-13 on the hub and on node A).  Our frames
# always have the same length, so this block only accepts a header within a few bit errors of that length and
# always passes exactly that many bits on.  Output and tags are the same as the original block's.
import numpy as _rs_np
import time as _rs_time


class _RsSyncCore(object):
    """Access code (<= thresh bit errors) + header (<= HDR_MAX_ERR bit errors from the known length, sent twice),
    then exactly nbytes*8 payload bits.  Pure numpy, no GNU Radio (so it can be checked on its own)."""
    HDR_MAX_ERR = 3

    def __init__(self, access_code, thresh, nbytes):
        code = str(access_code).strip()
        if not code or any(c not in "01" for c in code) or len(code) > 64:
            raise ValueError("bad access code %r" % (access_code,))
        self.code = _rs_np.array([1 if c == "1" else 0 for c in code], dtype=_rs_np.uint8)
        self.clen = len(self.code)
        self.hdr = _rs_np.array([int(c) for c in format(int(nbytes), "016b") * 2], dtype=_rs_np.uint8)
        self.span = self.clen + 32                       # access code + header
        self.thresh = int(thresh)
        self.nbits = 8 * int(nbytes)
        self.tail = _rs_np.zeros(0, dtype=_rs_np.uint8)  # bits not searched yet (fewer than span)
        self.need = 0                                    # payload bits still to pass on
        self.found = 0                                   # packets found (for the log)
        self.hdr_fixed = 0                               # ... of which with a damaged header

    def process(self, bits):
        """bits: array of 0/1 bytes.  Returns (payload bits to output, offsets of packet starts in them)."""
        data = _rs_np.concatenate((self.tail, _rs_np.asarray(bits, dtype=_rs_np.uint8) & 1))
        n = len(data)
        out, starts, olen = [], [], 0
        pos = 0
        good, gi = None, 0
        while pos < n:
            if self.need:
                take = min(self.need, n - pos)
                out.append(data[pos:pos + take])
                olen += take
                self.need -= take
                pos += take
                continue
            if n - pos < self.span:
                break
            if good is None:
                # every start position at once: access-code errors, then the header of the candidates
                win = _rs_np.lib.stride_tricks.sliding_window_view(data, self.clen)[:n - self.span + 1]
                cand = _rs_np.flatnonzero(_rs_np.count_nonzero(win != self.code, axis=1) <= self.thresh)
                if len(cand):
                    hw = _rs_np.lib.stride_tricks.sliding_window_view(data, 32)[cand + self.clen]
                    herr = _rs_np.count_nonzero(hw != self.hdr, axis=1)
                    ok = herr <= self.HDR_MAX_ERR
                    good, gerr = cand[ok], herr[ok]
                else:
                    good, gerr = cand, cand
            while gi < len(good) and good[gi] < pos:
                gi += 1
            if gi >= len(good):
                pos = max(pos, n - self.span + 1)       # all starts before this were searched
                break
            if gerr[gi]:
                self.hdr_fixed += 1
            pos = int(good[gi]) + self.span
            gi += 1
            self.found += 1
            starts.append(olen)
            self.need = self.nbits
        self.tail = data[pos:].copy()
        if out:
            return _rs_np.concatenate(out), starts
        return _rs_np.zeros(0, dtype=_rs_np.uint8), starts


def _rs_selftest(access_code, thresh, nbytes):
    """Frames with errors in the access code and header, split at awkward places: all must come out intact."""
    rng = _rs_np.random.RandomState(1)
    core = _RsSyncCore(access_code, thresh, nbytes)
    frames, stream = [], [rng.randint(0, 2, 100).astype(_rs_np.uint8)]
    for k in range(12):
        hdr = core.code.copy()
        if k % 3 == 1 and thresh >= 1:
            hdr[5] ^= 1                                  # one error in the access code
        h = core.hdr.copy()
        if k % 4 == 2:
            h[0] ^= 1                                    # the 2026-10-13 kind of damage: 0x8040
            h[16] ^= 1
        pay = rng.randint(0, 2, core.nbits).astype(_rs_np.uint8)
        frames.append(pay)
        stream += [hdr, h, pay]
        if k % 2:
            stream.append(rng.randint(0, 2, 37).astype(_rs_np.uint8))
    s = _rs_np.concatenate(stream)
    got, starts, base = [], [], 0
    for chunk in _rs_np.array_split(s, 17):
        o, st = core.process(chunk)
        starts += [base + x for x in st]
        got.append(o)
        base += len(o)
    got = _rs_np.concatenate(got)
    if len(starts) != len(frames) or len(got) != len(frames) * core.nbits:
        raise RuntimeError("self-test: %d of %d frames found" % (len(starts), len(frames)))
    for i, f in enumerate(frames):
        if starts[i] != i * core.nbits or not _rs_np.array_equal(got[starts[i]:starts[i] + core.nbits], f):
            raise RuntimeError("self-test: frame %d damaged" % i)


try:
    from gnuradio import gr as _rs_gr
    import pmt as _rs_pmt

    class _RsFixedSync(_rs_gr.basic_block):
        PENDING_MAX = 1 << 20

        def __init__(self, access_code, thresh, tag_name, nbytes):
            _rs_gr.basic_block.__init__(self, name="rs_fixed_sync", in_sig=[_rs_np.uint8], out_sig=[_rs_np.uint8])
            self.core = _RsSyncCore(access_code, thresh, nbytes)
            self.key = _rs_pmt.intern(tag_name)
            self.val = _rs_pmt.from_long(self.core.nbits)
            self.pending = _rs_np.zeros(0, dtype=_rs_np.uint8)
            self.tags = []                               # absolute output offsets of packet starts
            self.appended = 0                            # bits ever added to pending
            self.errors = 0
            self.t_report = None
            self.reported = (0, 0)
            try:
                self.set_tag_propagation_policy(_rs_gr.TPP_DONT)
            except Exception:
                pass

        def forecast(self, noutput_items, ninputs):
            return [0 if len(self.pending) else 1] * ninputs

        def general_work(self, input_items, output_items):
            try:
                inp = input_items[0]
                out = output_items[0]
                if len(self.pending) < self.PENDING_MAX:
                    if len(inp):
                        o, st = self.core.process(inp)
                        for s in st:
                            self.tags.append(self.appended + s)
                        if len(o):
                            self.pending = _rs_np.concatenate((self.pending, o))
                            self.appended += len(o)
                        self.consume(0, len(inp))
                now = _rs_time.time()
                if self.t_report is None:
                    self.t_report = now
                elif now - self.t_report >= 60.0:
                    self.t_report = now
                    f, h = self.core.found, self.core.hdr_fixed
                    if (f, h) != self.reported:
                        print("[run_station] packet sync (60 s): %d frames found, %d of them with a damaged header "
                              "(GNU Radio's correlator would have dropped those or frozen)"
                              % (f - self.reported[0], h - self.reported[1]), flush=True)
                        self.reported = (f, h)
                k = min(len(out), len(self.pending))
                if k:
                    out[:k] = self.pending[:k]
                    self.pending = self.pending[k:]
                    base = self.nitems_written(0)
                    while self.tags and self.tags[0] < base + k:
                        self.add_item_tag(0, self.tags.pop(0), self.key, self.val)
                return k
            except Exception as e:
                self.errors += 1
                if self.errors <= 3:
                    print("[run_station] WARNING: packet sync error: %r" % (e,), flush=True)
                try:
                    self.consume(0, len(input_items[0]))
                except Exception:
                    pass
                return 0

    def _rs_make_sync(access_code, thresh, tag_name, nbytes):
        """The fixed-length sync if it passes its self-test, else GNU Radio's own correlator (as before)."""
        try:
            _rs_selftest(access_code, thresh, nbytes)
            blk = _RsFixedSync(access_code, thresh, tag_name, nbytes)
            print("[run_station] packet sync: fixed %d-byte frames (self-test passed)" % nbytes, flush=True)
            return blk
        except Exception as e:
            print("[run_station] WARNING: fixed packet sync not available (%r) - using GNU Radio's "
                  "correlate_access_code_bb_ts" % (e,), flush=True)
            from gnuradio import digital as _rs_digital
            return _rs_digital.correlate_access_code_bb_ts(access_code, thresh, tag_name)
except Exception as _rs_e:                               # the block cannot be defined: keep GNU Radio's own
    _rs_err = _rs_e

    def _rs_make_sync(access_code, thresh, tag_name, nbytes):
        print("[run_station] WARNING: fixed packet sync not available (%r) - using GNU Radio's "
              "correlate_access_code_bb_ts" % (_rs_err,), flush=True)
        from gnuradio import digital as _rs_digital
        return _rs_digital.correlate_access_code_bb_ts(access_code, thresh, tag_name)
# ---- end of fixed-length packet sync ----
'''


def fix_packet_sync(code):
    """(2026-10-13) Replace digital.correlate_access_code_bb_ts by a fixed-length packet sync (FIXED_SYNC_CODE).
    GNU Radio's block takes the packet length from the header; a damaged header that still passes its check froze
    the whole RX chain on the hub and on node A (repack_bits_bb "requesting more input data than we can provide").
    Our frames always have the same length (payload of stream_to_tagged_stream + 4 CRC bytes), so the new block
    only accepts headers close to that length and always cuts exactly that many bits.  Same output and tags; the
    block keeps its name, so frame statistics and the QPSK patch still find it.  At start-up it tests itself and
    falls back to GNU Radio's block if anything is wrong.  Returns (code, note) or raises RuntimeError."""
    import re
    m = re.search(r"^( {8}self\.\w+ = )digital\.correlate_access_code_bb_ts\(\s*([\"'][01]+[\"'])\s*,\s*(\w+|[0-9]+)"
                  r"\s*,\s*([\"']\w+[\"'])\s*\)", code, re.M)
    if not m:
        raise RuntimeError("correlate_access_code_bb_ts(<code>, <thresh>, <tag>) not found")
    tag = m.group(4).strip("\"'")
    st = re.search(r"blocks\.stream_to_tagged_stream\(gr\.sizeof_char, 1, ([0-9]+), [\"']%s[\"']\)" % tag, code)
    crc = re.search(r"digital\.crc32_bb\(False, [\"']%s[\"'], True\)" % tag, code)
    hdr = re.search(r"digital\.header_format_default\((\w+), 0\)", code)
    if not st or not crc or not hdr:
        raise RuntimeError("frame length not found (stream_to_tagged_stream / crc32_bb / header_format_default)")
    key = re.search(r"^ {8}self\.%s = %s = ([\"'][01]+[\"'])" % (hdr.group(1), hdr.group(1)), code, re.M)
    if not key or key.group(1).strip("\"'") != m.group(2).strip("\"'"):
        raise RuntimeError("the header's access code is not the one the receiver searches for")
    nbytes = int(st.group(1)) + 4
    cls = re.search(r"^class \w+\(gr\.top_block", code, re.M)
    if not cls:
        raise RuntimeError("flowgraph class not found")
    code = code[:m.start()] + "%s_rs_make_sync(%s, %s, '%s', %d)" % (m.group(1), m.group(2), m.group(3), tag, nbytes) \
        + code[m.end():]
    code = code[:cls.start()] + FIXED_SYNC_CODE.lstrip("\n") + "\n\n" + code[cls.start():]
    compile(code, "flowgraph", "exec")
    return code, "packet sync: fixed %d-byte frames instead of correlate_access_code_bb_ts (--gr-sync: the old one)" % nbytes


PILOT_ADDR = "tcp://127.0.0.1:5558"          # (v36) the pilot estimator's records (ZMQ PUB in the flowgraph)

PILOT_CODE = r'''
# ---- run_station.py (v36) pilot estimator: per-frame SNR from the symbols every frame starts with ----
# Every frame on the air starts with the same 64 bits: the access code and the length header (sent twice).  They
# are pilots - known before the frame arrives - and once a frame passes its CRC, every one of its symbols is known.
# This block taps the symbols that the Costas loop hands to the decoder, finds the frames exactly the way the
# packet sync does, and estimates for every frame:
#   pilot SNR  complex gain and noise from the 64 known bits only (also for frames that fail the CRC)
#   SINR       the same over the whole frame (CRC passed): signal / (noise + inter-symbol interference)
#   SNR, SIR   a 5-tap least-squares channel estimate separates the noise from the inter-symbol interference
#   EVM        rms error vector / signal amplitude
# It only listens - nothing in the receive chain changes.  Results: 60-byte records on a ZMQ PUB socket for the
# app, and a summary line every 60 s (flowgraph.log).  A failure here only switches the estimator off.
import numpy as _pe_np
import struct as _pe_struct
import time as _pe_time
import zlib as _pe_zlib

_PE_REC = _pe_struct.Struct("<2sBBId6f16s4B")
_PE_QMAP = _pe_np.array([0, 1, 3, 2], dtype=_pe_np.int16)    # DQPSK: differential index <-> Gray value (self-inverse)
_PE_F_CRC, _PE_F_QPSK, _PE_F_TAPS, _PE_F_FILL = 1, 2, 4, 8
_PE_NAN = float("nan")


def _pe_db(x):
    """power ratio -> dB, limited to -30 .. +60"""
    if not x == x:
        return _PE_NAN
    if x <= 1e-3:
        return -30.0
    return min(60.0, 10.0 * float(_pe_np.log10(x)))


class _PilotCore(object):
    """Symbols after the Costas loop -> one record per frame.  Pure numpy, so it can be checked on its own.
    Decisions as GNU Radio's constellation_decoder_cb (BPSK: real > 0; DQPSK: quadrant 0 (+,+), 1 (-,+), 2 (-,-),
    3 (+,-)), then diff_decoder_bb (mod 2 / 4), map_bb ([0, 1] / [0, 1, 3, 2]) and unpack_k_bits_bb(2): the same
    bits as the packet sync sees, and the same frames (access code <= thresh bit errors, header <= 3)."""
    HDR_MAX_ERR = 3
    TAPS = 2                       # channel estimate h[-2..2]
    TAPS_EVERY_S = 0.02            # at most 50 channel estimates per second (CPU)
    KEEP = 4000                    # values kept for the 60-s summary

    def __init__(self, access_code, thresh, nbytes, bps, clock=None):
        code = str(access_code).strip()
        if not code or any(c not in "01" for c in code) or len(code) > 64:
            raise ValueError("bad access code %r" % (access_code,))
        self.bps = int(bps)
        if self.bps not in (1, 2):
            raise ValueError("bits per symbol %r" % (bps,))
        self.code = _pe_np.array([1 if c == "1" else 0 for c in code], dtype=_pe_np.uint8)
        self.clen = len(self.code)
        self.hdr = _pe_np.array([int(c) for c in format(int(nbytes), "016b") * 2], dtype=_pe_np.uint8)
        self.span = self.clen + 32                       # access code + header
        self.nbytes = int(nbytes)
        self.nbits = self.span + 8 * self.nbytes         # one frame on the air
        self.thresh = int(thresh)
        if self.nbits % self.bps or self.span % self.bps:
            raise ValueError("frame of %d bits with %d bits per symbol" % (self.nbits, self.bps))
        self.nsym = self.nbits // self.bps
        self.M = 2 * self.bps                            # BPSK 2 points, DQPSK 4
        if self.bps == 1:
            self.points = _pe_np.array([-1.0, 1.0], dtype=_pe_np.complex64)
        else:
            s = 0.7071067811865476
            self.points = _pe_np.array([s + 1j * s, -s + 1j * s, -s - 1j * s, s - 1j * s], dtype=_pe_np.complex64)
        known = _pe_np.concatenate((self.code, self.hdr)).astype(_pe_np.int16)
        if self.bps == 1:
            m = known
        else:
            m = _PE_QMAP[2 * known[0::2] + known[1::2]]
        # pilots: the reference symbol (the one before the frame, as decided) and then these differential steps
        self.steps = _pe_np.concatenate(([0], _pe_np.cumsum(m))).astype(_pe_np.int64)
        self.buf = _pe_np.zeros(1, dtype=_pe_np.complex64)       # buf[0] only serves as the reference
        self.clock = clock or _pe_time.time
        self.t_taps = -1e9
        self.count = 0
        self.new_stats()

    def new_stats(self):
        self.st = {'frames': 0, 'crc': 0, 'fill': 0, 'snr_p': [], 'sinr': [], 'snr_n': [], 'sir': [],
                   'taps': _pe_np.zeros(2 * self.TAPS + 1), 'ntaps': 0}

    def _decide(self, s):
        if self.bps == 1:
            return (s.real > 0).astype(_pe_np.int16)
        re, im = s.real > 0, s.imag > 0
        return _pe_np.where(re, _pe_np.where(im, 0, 3), _pe_np.where(im, 1, 2)).astype(_pe_np.int16)

    def _bits(self, d):
        """decisions -> bits (bit j belongs to symbol 1 + j // bps)"""
        m = (d[1:] - d[:-1]) % self.M
        if self.bps == 1:
            return m.astype(_pe_np.uint8)
        v = _PE_QMAP[m]
        out = _pe_np.empty(2 * len(v), dtype=_pe_np.uint8)
        out[0::2] = v >> 1
        out[1::2] = v & 1
        return out

    def process(self, sym):
        """sym: complex symbols (one per symbol, as the decoder gets them).  Returns the records of the frames that
        are complete now; keeps what a frame starting near the end still needs."""
        buf = _pe_np.concatenate((self.buf, _pe_np.asarray(sym, dtype=_pe_np.complex64)))
        d = self._decide(buf)
        b = self._bits(d)
        nb = len(b)
        recs = []
        pos = 0                                          # frames found end here: no new search before it
        cut = None
        if nb >= self.span:
            win = _pe_np.lib.stride_tricks.sliding_window_view(b, self.clen)[:nb - self.span + 1]
            cand = _pe_np.flatnonzero(_pe_np.count_nonzero(win != self.code, axis=1) <= self.thresh)
            if self.bps == 2:
                cand = cand[cand % 2 == 0]               # QPSK frames start on a symbol
            if len(cand):
                hw = _pe_np.lib.stride_tricks.sliding_window_view(b, 32)[cand + self.clen]
                cand = cand[_pe_np.count_nonzero(hw != self.hdr, axis=1) <= self.HDR_MAX_ERR]
            for p in cand:
                p = int(p)
                if p < pos:
                    continue                             # inside a frame found already
                if p + self.nbits > nb:
                    cut = p // self.bps                  # not complete yet: keep it from its reference symbol on
                    break
                recs.append(self._frame(buf, d, b, p))
                pos = p + self.nbits
        if cut is None:
            q = max(pos, nb - self.span + 1, 0)
            q -= q % self.bps
            cut = q // self.bps
        self.buf = buf[cut:].copy()
        if len(self.buf) > 4 * self.nsym:                # cannot happen; never let it grow
            self.buf = self.buf[-(self.nsym + 1):].copy()
        return recs

    @staticmethod
    def _one_tap(r, x):
        """r = h x + e: (h, noise variance) by least squares (|x| = 1)"""
        n = len(r)
        h = complex(_pe_np.vdot(x, r)) / n
        e = r - h * x
        return h, float(_pe_np.vdot(e, e).real) / max(1, n - 1)

    def _taps(self, r, x):
        """r[k] = sum_j h[j] x[k - j], j = -L..L, by least squares: (h, noise variance)"""
        L, K = self.TAPS, len(r)
        A = _pe_np.column_stack([x[L - j:K - L - j] for j in range(-L, L + 1)])
        y = r[L:K - L]
        h = _pe_np.linalg.lstsq(A, y, rcond=None)[0]
        e = y - A.dot(h)
        return h, float(_pe_np.vdot(e, e).real) / max(1, len(y) - (2 * L + 1))

    def _frame(self, buf, d, b, p):
        r0 = p // self.bps                               # the reference symbol: the one before the frame
        r = buf[r0:r0 + self.nsym + 1].astype(_pe_np.complex128)
        pay = _pe_np.packbits(b[p + self.span:p + self.nbits]).tobytes()
        data, crc = pay[:-4], pay[-4:]
        c = _pe_zlib.crc32(data) & 0xFFFFFFFF
        ok = c == _pe_struct.unpack("<I", crc)[0] or c == _pe_struct.unpack(">I", crc)[0]
        flags = (_PE_F_QPSK if self.bps == 2 else 0) | (_PE_F_CRC if ok else 0)
        fill = data[:2] == b"\x55\x55"
        if fill:
            flags |= _PE_F_FILL
        st = self.st
        st['frames'] += 1
        st['fill'] += int(fill)
        npil = len(self.steps)
        x = self.points[(int(d[r0]) + self.steps) % self.M].astype(_pe_np.complex128)
        h, v = self._one_tap(r[:npil], x)
        snr_p = _pe_db(abs(h) ** 2 / v) if v > 0 else 60.0
        evm = 100.0 * (v ** 0.5) / abs(h) if abs(h) > 0 else 999.0
        sinr = snr_n = sir = _PE_NAN
        taps = (0, 0, 0, 0)
        if ok:
            st['crc'] += 1
            xf = self.points[d[r0:r0 + self.nsym + 1]].astype(_pe_np.complex128)   # every decision is right
            h, v = self._one_tap(r, xf)
            sinr = _pe_db(abs(h) ** 2 / v) if v > 0 else 60.0
            evm = 100.0 * (v ** 0.5) / abs(h) if abs(h) > 0 else 999.0
            now = self.clock()
            if now - self.t_taps >= self.TAPS_EVERY_S:
                self.t_taps = now
                hh, vn = self._taps(r, xf)
                h0 = abs(hh[self.TAPS]) ** 2
                isi = float(sum(abs(hh[j]) ** 2 for j in range(len(hh)) if j != self.TAPS))
                snr_n = _pe_db(h0 / vn) if vn > 0 else 60.0
                sir = _pe_db(h0 / isi) if isi > 0 else 60.0
                rel = _pe_np.abs(hh) / max(abs(hh[self.TAPS]), 1e-12)
                taps = tuple(int(min(255, round(200 * rel[j]))) for j in (0, 1, 3, 4))
                flags |= _PE_F_TAPS
                st['taps'] += rel
                st['ntaps'] += 1
        for k, val in (('snr_p', snr_p), ('sinr', sinr), ('snr_n', snr_n), ('sir', sir)):
            if val == val and len(st[k]) < self.KEEP:
                st[k].append(val)
        self.count += 1
        return _PE_REC.pack(b"PE", 1, flags, self.count & 0xFFFFFFFF, self.clock(), snr_p, sinr, snr_n, sir,
                            min(evm, 999.0), abs(h), data[:16], *taps)

    def summary(self):
        """one line about the frames since the last call (for flowgraph.log)"""
        st = self.st
        self.new_stats()
        if not st['frames']:
            return None
        med = lambda a: ("%.1f" % float(_pe_np.median(a))) if a else "-"
        txt = ("%d frames (%d passed the CRC, %d fillers): pilot SNR median %s dB (min %s), whole-frame SINR %s dB, "
               "noise-only SNR %s dB, ISI %s dB below the signal"
               % (st['frames'], st['crc'], st['fill'], med(st['snr_p']),
                  ("%.1f" % min(st['snr_p'])) if st['snr_p'] else "-", med(st['sinr']), med(st['snr_n']),
                  med(st['sir'])))
        if st['ntaps']:
            t = st['taps'] / st['ntaps']
            txt += "; channel |h[-2..2]| / |h0| = %s" % " ".join("%.2f" % x for x in t)
        return txt


def _pe_frames_bits(code, nbytes, payloads):
    """(self-test) the bits a transmitter sends: access code + header + payload + CRC32 (little-endian), per frame"""
    hdr = [int(c) for c in format(int(nbytes), "016b") * 2]
    out = []
    for pl in payloads:
        crc = _pe_struct.pack("<I", _pe_zlib.crc32(pl) & 0xFFFFFFFF)
        bits = _pe_np.unpackbits(_pe_np.frombuffer(pl + crc, dtype=_pe_np.uint8))
        out.append(_pe_np.concatenate(([int(c) for c in code], hdr, bits)).astype(_pe_np.uint8))
    return out


def _pe_modulate(bits, bps, start=0):
    """(self-test) differential BPSK / DQPSK exactly as GNU Radio's generic_mod (Gray code, then diff. encoder)"""
    bits = _pe_np.asarray(bits, dtype=_pe_np.int64)
    if bps == 1:
        m = bits
    else:
        m = _PE_QMAP[2 * bits[0::2] + bits[1::2]].astype(_pe_np.int64)
    idx = (start + _pe_np.cumsum(m)) % (2 * bps)
    if bps == 1:
        pts = _pe_np.array([-1.0, 1.0], dtype=_pe_np.complex128)
    else:
        s = 0.7071067811865476
        pts = _pe_np.array([s + 1j * s, -s + 1j * s, -s - 1j * s, s - 1j * s])
    return pts[idx]


def _pe_selftest(access_code, thresh, nbytes, bps, snr_db=18.0):
    """Frames with known noise, a carrier rotation and a little inter-symbol interference, cut into awkward
    pieces: every frame must be found with its CRC, and the estimates must match what was put in."""
    rng = _pe_np.random.RandomState(11)
    core = _PilotCore(access_code, thresh, nbytes, bps, clock=lambda: 0.0)
    pls = [bytes(rng.randint(0, 256, nbytes - 4).astype(_pe_np.uint8)) for _ in range(8)]
    pls[3] = b"\x55" * (nbytes - 4)
    stream = [rng.randint(0, 2, 2 * 37).astype(_pe_np.uint8)]
    for f in _pe_frames_bits(access_code, nbytes, pls):
        stream.append(f)
    stream.append(rng.randint(0, 2, 2 * 200).astype(_pe_np.uint8))
    x = _pe_modulate(_pe_np.concatenate(stream), bps)
    isi = _pe_np.array([0.02, 0.06, 1.0, -0.05, 0.02])
    rot = 2 * _pe_np.pi / (2 * bps) * 3 + 0.05          # a carrier ambiguity the Costas loop may lock to, + a residual
    y = _pe_np.convolve(x, isi)[2:2 + len(x)] * (0.7 * _pe_np.exp(1j * rot))
    sig = 0.49
    nv = sig / 10 ** (snr_db / 10.0)
    y = y + (rng.randn(len(y)) + 1j * rng.randn(len(y))) * (nv / 2) ** 0.5
    recs = []
    for part in _pe_np.array_split(y, 23):
        recs += core.process(part)
    got = [_PE_REC.unpack(r) for r in recs]
    if len(got) != len(pls) or not all(g[2] & _PE_F_CRC for g in got):
        raise RuntimeError("self-test: %d of %d frames found, %d with their CRC"
                           % (len(got), len(pls), sum(1 for g in got if g[2] & _PE_F_CRC)))
    if [g[11] for g in got] != [p[:16] for p in pls]:
        raise RuntimeError("self-test: frames decoded wrongly")
    sir_true = 10 * _pe_np.log10(1.0 / float(_pe_np.sum(isi ** 2) - 1.0))
    sinr_true = -10 * _pe_np.log10(10 ** (-snr_db / 10.0) + 10 ** (-sir_true / 10.0))
    snr_p = float(_pe_np.median([g[5] for g in got]))
    sinr = float(_pe_np.median([g[6] for g in got]))
    if abs(sinr - sinr_true) > 1.5 or abs(snr_p - sinr_true) > 3.0:
        raise RuntimeError("self-test: SINR %.1f / pilot SNR %.1f dB, expected %.1f dB" % (sinr, snr_p, sinr_true))
    return "%d frames, SINR %.1f dB (set %.1f dB)" % (len(got), sinr, sinr_true)


try:
    from gnuradio import gr as _pe_gr

    class _RsPilotEst(_pe_gr.sync_block):
        BATCH = 2048                     # symbols per estimation round (or every 50 ms)

        def __init__(self, access_code, thresh, nbytes, bps, addr):
            _pe_gr.sync_block.__init__(self, name="rs_pilot_est", in_sig=[_pe_np.complex64], out_sig=None)
            self.core = _PilotCore(access_code, thresh, nbytes, bps)
            self.pend, self.npend = [], 0
            self.t_proc = _pe_time.time()
            self.t_report = self.t_proc
            self.errors = 0
            self.dropped = 0
            self.busy = 0.0
            self.sock = None
            import zmq as _pe_zmq
            self.zmq = _pe_zmq
            self.sock = _pe_zmq.Context.instance().socket(_pe_zmq.PUB)
            self.sock.setsockopt(_pe_zmq.SNDHWM, 2000)
            self.sock.setsockopt(_pe_zmq.LINGER, 0)
            self.sock.bind(addr)

        def work(self, input_items, output_items):
            inp = input_items[0]
            n = len(inp)
            try:
                if n:
                    self.pend.append(inp.copy())
                    self.npend += n
                now = _pe_time.time()
                if self.npend >= self.BATCH or (self.npend and now - self.t_proc >= 0.05):
                    data = self.pend[0] if len(self.pend) == 1 else _pe_np.concatenate(self.pend)
                    self.pend, self.npend, self.t_proc = [], 0, now
                    recs = self.core.process(data)
                    if recs:
                        try:
                            self.sock.send(b"".join(recs), self.zmq.NOBLOCK)
                        except Exception:
                            self.dropped += 1
                    self.busy += _pe_time.time() - now
                if now - self.t_report >= 60.0:
                    span, self.t_report = now - self.t_report, now
                    txt = self.core.summary()
                    if txt:
                        print("[run_station] pilot estimator (60 s): %s; %.1f %% of one CPU core%s"
                              % (txt, 100.0 * self.busy / span,
                                 (", %d record batches not sent" % self.dropped) if self.dropped else ""), flush=True)
                    self.busy, self.dropped = 0.0, 0
            except Exception as e:
                self.errors += 1
                self.pend, self.npend = [], 0
                if self.errors <= 3:
                    print("[run_station] WARNING: pilot estimator error: %r" % (e,), flush=True)
            return n

    def _rs_make_pilot(access_code, thresh, nbytes, bps, addr):
        """The estimator if it passes its self-test and can open its port, else None (the flowgraph runs without)."""
        try:
            note = _pe_selftest(access_code, thresh, nbytes, bps)
            blk = _RsPilotEst(access_code, thresh, nbytes, bps, addr)
            print("[run_station] pilot estimator: per-frame SNR on %s (%s, self-test passed: %s)"
                  % (addr, "QPSK" if int(bps) == 2 else "BPSK", note), flush=True)
            return blk
        except Exception as e:
            print("[run_station] WARNING: pilot estimator not available (%r) - the flowgraph runs without it" % (e,),
                  flush=True)
            return None
except Exception as _pe_e:                               # no GNU Radio block possible: no estimator
    _pe_err = _pe_e

    def _rs_make_pilot(access_code, thresh, nbytes, bps, addr):
        print("[run_station] WARNING: pilot estimator not available (%r)" % (_pe_err,), flush=True)
        return None
# ---- end of the pilot estimator ----
'''


def add_pilot(code, addr=PILOT_ADDR):
    """(v36) Add the pilot estimator (PILOT_CODE) to a flowgraph copy: the classes before the flowgraph class, and at
    the end of __init__ the block, connected to the output of the block that feeds the constellation decoder (the
    Costas loop after the symbol sync, in BPSK and in QPSK copies).  It only reads that stream.  Uses the access code
    and threshold the packet sync uses.  Raises RuntimeError when a patch point is not as expected."""
    import re
    if "class _PilotCore(" in code:
        return code, "pilot estimator already there"
    dec = re.findall(r"^ {8}self\.(\w+) = digital\.constellation_decoder_cb\(", code, re.M)
    if len(dec) != 1:
        raise RuntimeError("expected one constellation decoder, found %d" % len(dec))
    feed = re.findall(r"self\.connect\(\(self\.(\w+), 0\), \(self\.%s, 0\)\)" % re.escape(dec[0]), code)
    if len(feed) != 1:
        raise RuntimeError("the constellation decoder %s is fed by %d blocks" % (dec[0], len(feed)))
    m = re.search(r"_rs_make_sync\(\s*([\"'][01]+[\"'])\s*,\s*(\w+|[0-9]+)\s*,\s*[\"']\w+[\"']\s*,\s*([0-9]+)\s*\)", code)
    if m:
        akey, thresh, nbytes = m.group(1), m.group(2), int(m.group(3))
    else:
        m = re.search(r"digital\.correlate_access_code_bb_ts\(\s*([\"'][01]+[\"'])\s*,\s*(\w+|[0-9]+)\s*,", code)
        st = re.search(r"blocks\.stream_to_tagged_stream\(gr\.sizeof_char, 1, ([0-9]+), ", code)
        if not m or not st:
            raise RuntimeError("access code / frame length not found")
        akey, thresh, nbytes = m.group(1), m.group(2), int(st.group(1)) + 4
    cls = re.search(r"^class \w+\(gr\.top_block", code, re.M)
    if not cls:
        raise RuntimeError("flowgraph class not found")
    bps = flowgraph_bps(code)
    code = code[:cls.start()] + PILOT_CODE.lstrip("\n") + "\n\n" + code[cls.start():]
    pos = fg_init_end(code)
    if pos is None:
        raise RuntimeError("could not find the end of the flowgraph's __init__")
    add = ("        # ---- added by run_station.py (v36): pilot estimator - per-frame SNR from the known symbols ----\n"
           "        self._rs_pilot = _rs_make_pilot(%s, %s, %d, %d, %r)\n"
           "        if self._rs_pilot is not None:\n"
           "            self.connect((self.%s, 0), (self._rs_pilot, 0))\n" % (akey, thresh, nbytes, bps, addr, feed[0]))
    code = code[:pos].rstrip("\n") + "\n" + add + "\n" + code[pos:]
    compile(code, "flowgraph", "exec")
    return code, "pilot estimator (v36) on %s: frames of %d bytes, %s, reads %s's output" % (
        addr, nbytes, "QPSK" if bps == 2 else "BPSK", feed[0])


class FatalSetup(Exception):
    pass


def fg_has_option(code, opt):
    return ('"--%s"' % opt.replace("_", "-")) in code


def set_in_flowgraph(code, opt, value):
    """Write a setting into the flowgraph code when GRC made it a fixed number, not a parameter.
    Returns (new code, True) or (code, False) if the place was not found."""
    import re
    src = re.search(r"^ {8}self\.(\w+) = iio\.(?:fmcomms2|pluto)_source\w*\(", code, re.M)
    snk = re.search(r"^ {8}self\.(\w+) = iio\.(?:fmcomms2|pluto)_sink\w*\(", code, re.M)
    num = r"\(?-?[0-9][0-9.eE+-]*\)?"
    if opt in ("rx_gain", "rx_freq") and src:
        call = "set_gain(0, " if opt == "rx_gain" else "set_frequency("
        pat = r"^( {8}self\.%s\.%s)%s\)" % (re.escape(src.group(1)), re.escape(call), num)
    elif opt in ("tx_atten", "tx_freq") and snk:
        call = "set_attenuation(0, " if opt == "tx_atten" else "set_frequency("
        pat = r"^( {8}self\.%s\.%s)%s\)" % (re.escape(snk.group(1)), re.escape(call), num)
    elif opt in ("agc_rate", "agc_max_gain"):
        m = re.search(r"analog\.agc_cc\((%s), (%s), (%s), (%s)\)" % (num, num, num, num), code)
        if not m:
            return code, False
        parts = [m.group(1), m.group(2), m.group(3), m.group(4)]
        parts[0 if opt == "agc_rate" else 3] = repr(float(value))
        return code[:m.start()] + "analog.agc_cc(%s)" % ", ".join(parts) + code[m.end():], True
    else:
        return code, False
    new, n = re.subn(pat, lambda m: "%s%s)" % (m.group(1), repr(int(value) if opt.endswith("freq") else float(value))),
                     code, count=1, flags=re.M)
    return new, n == 1


def add_gain_control(code, control=True):
    """Add the level output (and, with control=True, the RX gain control over XML-RPC) to a flowgraph
    generated by GRC.  The level output also lets the app notice a stalled flowgraph."""
    import re
    if "# ---- added by run_station.py: signal level output" in code:
        return code             # (only this addition's own marker: v27 of 2026-10-13 matched the packet sync's)
    m = re.search(r"^ {8}self\.(\w+) = iio\.(?:fmcomms2|pluto)_source\w*\(", code, re.M)
    if not m:
        raise RuntimeError("--auto-gain: no Pluto source found in the flowgraph")
    source = m.group(1)
    # the RX resampler (Pluto rate -> samp_rate) is the block the Pluto source feeds; there may also be a TX one
    fed = re.findall(r"self\.connect\(\(self\.%s, 0\), \(self\.(\w+), 0\)\)" % re.escape(source), code)
    rs = [b for b in fed if re.search(r"^ {8}self\.%s = filter\.(?:rational_resampler|fir_filter|freq_xlating)"
                                       % re.escape(b), code, re.M)]
    if not rs:
        raise RuntimeError("no resampler after the Pluto source found in the flowgraph (it feeds: %s)"
                           % (", ".join(fed) or "nothing"))
    resampler = rs[0]
    if not re.search(r"^ {8}self\.samp_rate = ", code, re.M):
        raise RuntimeError("--auto-gain: no samp_rate variable found in the flowgraph")
    m = re.search(r"zeromq\.pub_sink\(gr\.sizeof_\w+, 1, '[^']*'(.*)\)\s*$", code, re.M)
    pubtail = m.group(1) if m else ", 100, False, (-1)"
    m = re.search(r"^ {8}self\.%s\.set_gain\(0, ([0-9.]+)\)" % re.escape(source), code, re.M)
    gain = "self.rx_gain" if re.search(r"^ {8}self\.rx_gain = ", code, re.M) else (m.group(1) if m else "50")
    m = re.search(r"^ {8}self\.%s\.set_gain_mode\(0, ('[a-z_]+')\)" % re.escape(source), code, re.M)
    mode = m.group(1) if m else "''"
    pos = fg_init_end(code)
    if pos is None:
        raise RuntimeError("--auto-gain: could not find the end of the flowgraph's __init__")
    add = (AUTO_GAIN_CODE.replace("@@CONTROL@@", GAIN_CONTROL_CODE if control else "")
           .replace("@@PUBTAIL@@", pubtail).replace("@@RESAMPLER@@", resampler)
           .replace("@@SOURCE@@", source).replace("@@GAIN@@", gain).replace("@@MODE@@", mode)
           + "        # ---- end of run_station.py additions ----\n")
    code = code[:pos].rstrip("\n") + "\n" + add + "\n" + code[pos:]
    m = re.search(r"^(?:from|import) ", code, re.M)        # first import: switch on Python's crash dumps
    if m and "from __future__" not in code:
        code = (code[:m.start()] + "import faulthandler as _rs_fh  # added by run_station.py: crash dumps\n"
                "_rs_fh.enable()\n" + code[m.start():])
    compile(code, "flowgraph", "exec")         # never start a flowgraph we broke
    return code


class Station:
    def __init__(self, a, app_args):
        self.a = a
        self.app_args = app_args
        self.name = ("hub" if a.role == 'hub' else "node%s" % a.node) + ("_test%s" % a.node if a.test and a.role == 'hub' else "_test" if a.test else "")
        self.stamp = time.strftime("%Y%m%d_%H%M%S")
        self.dir = os.path.join(HERE, "logs", "%s_%s" % (self.name, self.stamp))
        os.makedirs(self.dir, exist_ok=True)
        self.events = open(os.path.join(self.dir, "station.log"), "w", encoding="utf-8")
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.fg = None
        self.app = None
        self.restarts = 0
        self.fg_fault = None
        self.fg_started = 0.0
        self.sdr_reachable = False
        self.versions = []
        # (v34) the role the flowgraph runs in now: with --failover the hub starts on the node frequencies (it
        # listens first) and any station may change role when the app asks (ROLE-SWITCH)
        self.cur_role = 'node' if a.role == 'node' else 'hub'
        self.e_start_role = None
        if a.role == 'hub' and getattr(a, 'failover', False) and not a.test:
            self.e_start_role = self.failover_start_role()
            self.cur_role = 'hub' if self.e_start_role == 'hub' else 'node'
        self.role_switches = 0
        self.copies = {}                  # (v27) rate -> flowgraph copy, with --adaptive-rate
        self.copy_rates = {}
        self.cur_rate = None
        self.adaptive_on = False
        self.switching = False
        self.switch_lock = threading.Lock()
        self.rate_switches = 0

    def failover_start_role(self):
        """(v34) hub with --failover: does hub E start as the hub at once ('hub'), or on the node frequencies to listen
        for an acting hub first ('listen')?  The same rule as the app (sdr_link.e_start_plan), decided here because
        the flowgraph has to start with the matching frequencies; the app is told with --start-role."""
        try:
            if HERE not in sys.path:
                sys.path.insert(0, HERE)
            import sdr_link as L
            folder = os.path.join(HERE, "failover_state")
            if "--state-dir" in self.app_args:
                folder = self.app_args[self.app_args.index("--state-dir") + 1]
            if getattr(self.a, 'new_session', False):
                self.ev("failover: hub E starts as the hub at once (--new-session: no node runs the network)")
                return 'hub'
            plan, why = L.e_start_plan(L.FailoverStore(folder, 'E'))
        except Exception as e:
            self.ev("WARNING: could not read the failover state (%s: %s) - the hub listens first" % (type(e).__name__, e))
            return 'listen'
        if plan == 'hub':
            self.ev("failover: hub E starts as the hub at once (%s)" % why)
        else:
            self.ev("failover: hub E starts on the node frequencies and listens for an acting hub first (%s)" % why)
        return plan

    # ------------------------------------------------------------------ logging
    def ev(self, msg):
        line = "%s %s" % (datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3], msg)
        with self.lock:
            try:
                self.events.write(line + "\n")
                self.events.flush()
            except Exception:
                pass
        say("[station] " + line)

    def _pump(self, proc, path, tag, echo):
        """Copy a child's output to its log. Must never stop reading: a full pipe would freeze the child."""
        with open(path, "a", encoding="utf-8", errors="replace") as f:
            for raw in iter(proc.stdout.readline, b""):
                try:
                    text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    if '"POST /RPC2' in text:
                        continue            # one line per gain change from an XML-RPC server: not useful
                    stamp = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
                    f.write("%s %s\n" % (stamp, text))
                    f.flush()
                    if echo:
                        say("[%s] %s" % (tag, text))
                    low = text.lower()
                    if any(k in low for k in ("error", "unable", "exception", "traceback", "warning")):
                        self.ev("%s says: %s" % (tag, text.strip()))
                    if proc is self.fg and any(k in low for k in FG_FAULTS) and self.fg_fault is None:
                        self.fg_fault = time.time()       # the SDR stream broke: see watch_fg
                    if proc is self.fg and FG_FREEZE in low and self.fg_fault is None:
                        # (2026-10-13) a block of the RX chain waits for more data than its buffer can hold: the
                        # receiver is frozen for good (a damaged packet header with GNU Radio's correlator).
                        # Restart now instead of waiting ~40 s for the level output to stop.
                        self.ev("the flowgraph's receive chain froze (%s) - restarting it now" % text.strip()[:160])
                        self.fg_fault = time.time() - FG_FAULT_WAIT + 0.5
                    if proc is self.app and "FLOWGRAPH-STALLED" in text and self.fg_fault is None \
                            and time.time() - self.fg_started > 20.0 and not self.switching:
                        # the hub app saw the SDR samples stop although the flowgraph still runs: restart it now
                        self.fg_fault = time.time() - FG_FAULT_WAIT
                    if proc is self.app and "[sdr_link] ROLE-SWITCH" in text:
                        # (v34) the app changes role (failover): flowgraph with the other role's frequencies
                        try:
                            parts = text.split("ROLE-SWITCH", 1)[1].split()
                            role, rate = parts[0], (int(parts[1]), int(parts[2]))
                            if role not in ROLE_FREQ:
                                raise ValueError(role)
                        except (ValueError, IndexError):
                            self.ev("ERROR: cannot read the role request in: %s" % text.strip())
                        else:
                            threading.Thread(target=self.switch_role, args=(role, rate), daemon=True).start()
                    if proc is self.app and "[sdr_link] RATE-SWITCH" in text:
                        # (v27) the app asks for the flowgraph at another rate (adaptive rate)
                        try:
                            parts = text.split("RATE-SWITCH", 1)[1].split()
                            rate = (int(parts[0]), int(parts[1]) if len(parts) > 1 else 1)   # (v29) rate, bps
                        except (ValueError, IndexError):
                            self.ev("ERROR: cannot read the rate in: %s" % text.strip())
                        else:
                            threading.Thread(target=self.switch_rate, args=(rate,), daemon=True).start()
                    if tag == "flowgraph" and ("address in use" in low or "address already in use" in low):
                        self.ev("the flowgraph could not open its network port: it is still in use (by a flowgraph "
                                "that did not end, or one that ended moments ago). It is restarted until the port "
                                "is free; if this lasts, close all python windows of this station and start again.")
                except Exception as e:
                    # (v29) never stop reading - but say so (the first few times), a silent error here hides bugs
                    self._pump_errors = getattr(self, '_pump_errors', 0) + 1
                    if self._pump_errors <= 3:
                        try:
                            self.ev("INTERNAL: error while reading the %s output (%s: %s) - reading on"
                                    % (tag, type(e).__name__, e))
                        except Exception:
                            pass

    # ------------------------------------------------------------------ flowgraph
    def fg_script(self):
        """The flowgraph copy to run.  (v27) With --adaptive-rate: one copy per mode (v29: rate + BPSK/QPSK), all
        prepared (and checked) now, so a switch only has to stop one flowgraph and start another."""
        modes = self.adaptive_rates()
        if not modes:
            return self._write_copy(self.a.samp_rate, "tranceiver_station_%s.py" % self.name, True,
                                    2 if self.a.modulation == "qpsk" else 1)
        start = self.start_mode
        self.copies, self.copy_rates = {}, {}
        for m in modes:
            try:
                path = self._write_copy(m[0], "tranceiver_station_%s_%s.py" % (self.name, mode_arg(m)), m == start,
                                        m[1])
            except FatalSetup as e:
                if m == start:
                    raise
                self.ev("WARNING: no flowgraph copy for %s (%s) - adaptive rate leaves it out" % (mode_text(m), e))
                continue
            self.copies[m] = path
            self.copy_rates[m] = dict(self.fg_rates)
        self.fg_rates = dict(self.copy_rates[start])
        self.cur_rate = start
        self.ev("adaptive rate: flowgraph copies prepared for %s; starting at %s"
                % (", ".join(mode_text(m) for m in mode_ladder(self.copies)), mode_text(start)))
        out = sorted(set(self.a.modes) - set(mode_ladder(self.a.modes)), key=lambda m: m[0] * m[1])
        if out:
            self.ev("adaptive rate (v33): %s left out - QPSK is only used above the fastest BPSK rate, and BPSK "
                    "already reaches that speed" % ", ".join(mode_text(m) for m in out))
        return self.copies[start]

    def adaptive_rates(self):
        """(v27) the modes this station may switch between, by speed (None = fixed)"""
        if not self.a.adaptive_rate or self.a.test:
            return None
        start = self.start_mode
        ladder = mode_ladder([m for m in self.a.modes if m[0] * m[1] != start[0] * start[1]] + [start])
        return ladder

    @property
    def start_mode(self):
        """(v29) --samp-rate / --modulation, or the slowest mode of --rates"""
        bps = 2 if self.a.modulation == "qpsk" else 1
        if self.a.samp_rate or not self.a.adaptive_rate:
            return int(self.a.samp_rate or 48000), bps
        return mode_ladder(self.a.modes)[0]

    @property
    def start_rate(self):
        return self.start_mode[0]

    def _write_copy(self, rate, fname, verbose, bps=1):
        """A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain
        mode switched if asked (GRC cannot parametrise it); the level output (lets the app notice a stalled
        flowgraph); for --auto-gain the gain control; for --frame-stats the frame counters.
        If the extras cannot be added, the flowgraph runs without them (with a warning).  A rate that cannot be
        set raises FatalSetup: the station must not run with the app and the flowgraph at different rates."""
        import re
        mode = self.a.rx_gain_mode
        self.levels_added = False
        self.mode_patched = False
        ev = self.ev if verbose else (lambda msg: None)
        with open(self.a.flowgraph, "r", encoding="utf-8") as f:
            code = f.read()
        if rate or self.a.tx_buffer or self.a.rx_buffer:
            try:
                code, notes = retune_flowgraph(code, rate, self.a.tx_buffer, self.a.rx_buffer)
            except RuntimeError as e:
                raise FatalSetup("cannot switch %s to %s kS/s / buffers %s %s: %s"
                                 % (os.path.basename(self.a.flowgraph), rate and "%g" % (rate / 1e3), self.a.tx_buffer,
                                    self.a.rx_buffer, e))
            for n in notes:
                ev("flowgraph copy: " + n)
        if bps == 2:
            try:
                code, notes = set_modulation(code, "qpsk")
            except RuntimeError as e:
                raise FatalSetup("cannot switch %s to QPSK: %s" % (os.path.basename(self.a.flowgraph), e))
            for n in notes:
                ev("flowgraph copy: " + n)
            if getattr(self.a, 'packing', 'on') == 'on':
                try:
                    code, note = set_packet_len(code)       # (v38 protocol 8) the app sends packets of 204 bytes
                except RuntimeError as e:
                    raise FatalSetup("cannot set the QPSK packet length in %s: %s (run with --packing off on every "
                                     "PC)" % (os.path.basename(self.a.flowgraph), e))
                ev("flowgraph copy: " + note)
        elif self.a.rx_mf:
            try:
                code, notes = improve_rx(code)
                for n in notes:
                    ev("flowgraph copy (--rx-mf): " + n)
            except RuntimeError as e:
                self.ev("WARNING: --rx-mf: %s - this BPSK copy keeps the receiver as generated" % e)
        if self.a.frame_stats:
            try:
                code = add_frame_stats(code)
                ev("flowgraph copy: frame statistics added (flowgraph.log, every 10 s)")
            except Exception as e:
                self.ev("WARNING: %s - running without frame statistics" % e)
        self.fg_rates = {k: _num(code, k) for k in ("samp_rate", "sps", "usrp_rate")}
        self.fg_rates['bps'] = flowgraph_bps(code)
        m = re.search(r"iio\.(?:fmcomms2|pluto)_sink\w*\([^\n]*\[True, True\], ([0-9]+)", code)
        self.fg_rates['tx_buffer'] = int(m.group(1)) if m else None
        m = re.search(r"iio\.(?:fmcomms2|pluto)_source\w*\([^\n]*\[True, True\], ([0-9]+)", code)
        self.fg_rates['rx_buffer'] = int(m.group(1)) if m else None
        if mode:
            modes = ("'manual'", "'slow_attack'", "'fast_attack'", "'hybrid'")
            found = [m for m in modes if "set_gain_mode(0, %s)" % m in code]
            if len(found) != 1:
                ev("WARNING: could not find the RX gain mode in %s - it keeps the mode set in GRC ('Gain Mode "
                   "(RX1)')" % os.path.basename(self.a.flowgraph))
            else:
                code = code.replace("set_gain_mode(0, %s)" % found[0], "set_gain_mode(0, '%s')" % mode)
                self.mode_patched = True
        self.fg_args = []
        for opt in FG_OPTIONS:
            v = self.option_value(opt)
            if v is None:
                continue
            if fg_has_option(code, opt):
                self.fg_args += ["--" + opt.replace("_", "-"), str(int(v)) if opt.endswith("freq") else repr(float(v))]
            else:
                code, ok = set_in_flowgraph(code, opt, v)
                if ok:
                    ev("%s = %s written into the flowgraph copy (%s has no %s parameter)"
                       % (opt, v, os.path.basename(self.a.flowgraph), opt))
                elif opt.endswith("freq"):
                    raise RuntimeError("cannot set %s: the flowgraph has neither a %s parameter nor a fixed "
                                       "frequency to change" % (opt, opt))
                elif not (opt == "rx_gain" and self.a.rx_gain is None):
                    ev("WARNING: --%s ignored: %s has no %s parameter and no fixed value to change"
                       % (opt.replace("_", "-"), os.path.basename(self.a.flowgraph), opt))
        if not self.a.gr_sync:
            try:
                code, note = fix_packet_sync(code)
                ev("flowgraph copy: " + note)
            except Exception as e:
                self.ev("WARNING: %s - the flowgraph keeps GNU Radio's packet correlator" % e)
        try:
            # (v34) with --failover every station may become the hub: every copy gets the gain control
            code = add_gain_control(code, control=self.a.auto_gain or getattr(self.a, 'failover', False))
            self.levels_added = True
        except Exception as e:
            self.ev("WARNING: %s - the flowgraph runs without the level output%s" %
                    (e, " and automatic gain stays OFF" if self.a.auto_gain else ""))
        self.pilot_added = False
        if getattr(self.a, 'pilot', False):
            try:
                code, note = add_pilot(code)          # (v36) per-frame SNR from the known symbols
                ev("flowgraph copy: " + note)
                self.pilot_added = True
            except Exception as e:
                self.ev("WARNING: %s - the flowgraph runs without the pilot estimator (no SNR readings)" % e)
        try:
            code = quiet_show(code)                   # (v38) restarted flowgraph windows open behind the chat
        except Exception as e:
            self.ev("WARNING: %s - a restarted flowgraph window may cover the chat window" % e)
        self.check_copy(code, fname, ev)
        out = os.path.join(os.path.dirname(self.a.flowgraph), fname)
        with open(out, "w", encoding="utf-8") as f:
            f.write(code)
        return out

    def check_copy(self, code, fname, ev):
        """(v30) Look into the finished copy for every addition it should have.  On 2026-10-13 the level output and
        the gain control were silently missing (a marker clash), which turned auto gain OFF and left every station
        waiting for ever after the first rate switch.  Anything missing is now an ERROR in station.log, and the app
        is not told to expect what is not there."""
        import re
        cls = re.search(r"^class \w+\(gr\.top_block", code, re.M)
        body = code[cls.start():] if cls else ""          # the flowgraph class: where these must be
        have = {
            "level output": "self._ag_pub = zeromq.pub_sink" in body,
            "gain control": "_AgServer(('127.0.0.1', 18080)" in body,
            # (v35) the listening turns retune the flowgraph through the same XML-RPC server
            "frequency control": "def set_rx_freq(self, value):" in body and "self.tb.set_tx_freq(" in body
                                 and bool(re.search(r"^    def set_rx_freq\(self, rx_freq\):", code, re.M))
                                 and bool(re.search(r"^    def set_tx_freq\(self, tx_freq\):", code, re.M)),
            "fixed packet sync": "_rs_make_sync(" in body and "class _RsFixedSync(" in code,
            "matched filter + Gardner timing": "self._qpsk_mf = filter.fir_filter_ccf" in body and
                                                "digital.TED_GARDNER" in body,
            "QPSK carrier pre-correction": "self._qpsk_costas_pre = digital.costas_loop_cc" in body,
            # (v36) --pilot
            "pilot estimator": "self._rs_pilot = _rs_make_pilot(" in body and "class _PilotCore(" in code,
            # (v38) restarts open the window behind the chat window
            "quiet window": "def _rs_show(tb):" in code and bool(re.search(r"^    _rs_show\(tb\)", code, re.M)),
        }
        want = {"level output": True, "gain control": bool(self.a.auto_gain or getattr(self.a, 'failover', False)),
                "frequency control": bool(getattr(self.a, 'auto_hub', False)),
                "fixed packet sync": not self.a.gr_sync,
                "matched filter + Gardner timing": bool(self.a.rx_mf) and flowgraph_bps(code) != 2,
                "QPSK carrier pre-correction": flowgraph_bps(code) == 2,
                "pilot estimator": bool(getattr(self.a, 'pilot', False)),
                "quiet window": True}
        missing = [k for k in want if want[k] and not have[k]]
        for k in missing:
            self.ev("ERROR: the flowgraph copy %s has no %s although it should - %s" % (
                fname, k, {"level output": "rate switches fall back to a 25 s wait, no stall detection",
                           "gain control": "automatic gain stays OFF",
                           "frequency control": "this station cannot take listening turns (auto hub measures less)",
                           "fixed packet sync": "GNU Radio's correlator is used (it can freeze)",
                           "matched filter + Gardner timing": "this BPSK copy keeps its old receiver",
                           "QPSK carrier pre-correction": "QPSK cannot work",
                           "pilot estimator": "this station measures no SNR (--pilot)",
                           "quiet window": "a restarted flowgraph window may cover the chat window"}[k]))
        if not have["level output"]:
            self.levels_added = False
        ev("flowgraph copy %s contains: %s" % (fname, ", ".join(k for k in have if have[k]) or "no additions"))

    def role_freqs(self, role=None):
        """(tx, rx) for `role` (default: the role the flowgraph runs in now).  --tx-freq / --rx-freq are this
        station's own role's frequencies; the other role uses them swapped (v34 failover)."""
        tx, rx = ROLE_FREQ[self.a.role]
        tx, rx = self.a.tx_freq or tx, self.a.rx_freq or rx
        role = role or getattr(self, 'cur_role', self.a.role)
        return (tx, rx) if role == self.a.role else (rx, tx)

    def option_value(self, opt):
        """The value the launcher wants for a flowgraph setting, or None (leave the flowgraph's own)."""
        tx, rx = self.role_freqs()
        if opt == "tx_freq":
            return tx
        if opt == "rx_freq":
            return rx
        v = getattr(self.a, opt)
        if opt == "rx_gain" and v is None and self.a.auto_gain:
            v = 50.0                        # starting gain for the automatic gain search
        return v

    def fg_cmd(self):
        args = getattr(self, 'fg_args', None)
        if args is None:                    # running the original file (no copy): parameters only
            args = []
            for opt in ("tx_freq", "rx_freq"):
                v = self.option_value(opt)
                args += ["--" + opt.replace("_", "-"), str(int(v))]
        else:
            # (v34) the frequencies follow the role the flowgraph runs in now (they were written for the start role)
            args = list(args)
            for opt in ("tx_freq", "rx_freq"):
                flag = "--" + opt.replace("_", "-")
                if flag in args:
                    i = args.index(flag)
                    args[i + 1] = str(int(self.option_value(opt)))
        return [sys.executable, "-u", self.script] + args

    def start_fg(self):
        self.fg_fault = None
        self.fg_started = time.time()
        cmd = self.fg_cmd()
        # (v38) every start after the first (mode change, role change, fault restart) opens the flowgraph window
        # behind the other windows, without taking the focus: it no longer covers the chat window
        self.fg_starts = getattr(self, 'fg_starts', 0) + 1
        env = dict(os.environ, RS_FG_BEHIND="1" if self.fg_starts > 1 else "0")
        self.ev("starting flowgraph: %s" % " ".join(cmd))
        if self.fg_starts > 1:
            self.ev("flowgraph window: opens behind the other windows (start #%d)" % self.fg_starts)
        self.fg = subprocess.Popen(cmd, cwd=os.path.dirname(self.a.flowgraph), stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, bufsize=0, env=env)
        threading.Thread(target=self._pump, args=(self.fg, os.path.join(self.dir, "flowgraph.log"), "flowgraph", True),
                         daemon=True).start()

    def watch_fg(self):
        last_restart = 0.0
        quick = 0
        while not self.stop.is_set():
            time.sleep(0.5)
            if self.switching:
                continue                            # (v27) switch_rate stops and starts the flowgraph itself
            if self.fg is not None and self.fg.poll() is None and self.fg_fault is not None \
                    and time.time() - self.fg_fault > FG_FAULT_WAIT and not self.a.no_restart:
                # after "Unable to refill buffer" GNU Radio stops streaming but the window stays open (the
                # frozen plots of 2026-10-08): end it, so it is restarted below
                self.ev("the SDR stream stopped and the flowgraph did not exit - stopping it so it can be restarted")
                self.fg_fault = None
                try:
                    self.fg.terminate()
                    self.fg.wait(5)
                except Exception:
                    try:
                        self.fg.kill()
                    except Exception:
                        pass
            if self.fg is None or self.fg.poll() is None:
                continue
            with self.switch_lock:
                if self.switching or self.fg.poll() is None:
                    continue
            rc = self.fg.returncode
            if self.stop.is_set():
                break
            self.ev("FLOWGRAPH EXITED with code %d (0x%08X)%s" % (rc, rc & 0xFFFFFFFF,
                    " - Windows fail-fast abort" if (rc & 0xFFFFFFFF) == 0xC0000409 else ""))
            if self.stop.is_set():
                break
            if self.a.no_restart:
                self.ev("not restarting (--no-restart)")
                self.fg = None
                continue
            ran = time.time() - self.fg_started
            quick = quick + 1 if ran < 30.0 else 0          # it keeps failing right away (SDR unreachable?)
            wait = max(0.0, 5.0 - (time.time() - last_restart)) + min(20.0, 4.0 * max(0, quick - 1))
            if quick >= 3 and quick % 3 == 0:
                self.ev("the flowgraph failed %d times in a row within 30 s of starting - check the SDR "
                        "(power, Ethernet cable, ping %s); retrying every %.0f s" % (quick, self.a.sdr_ip, 2.0 + wait))
            time.sleep(2.0 + wait)
            if self.stop.is_set():
                break
            with self.switch_lock:
                # (v34) a rate or role switch may have started a new flowgraph while we waited: never start a second
                # one (it would fail on the busy ports while the first keeps the SDR)
                if self.switching or (self.fg is not None and self.fg.poll() is None):
                    continue
                self.restarts += 1
                last_restart = time.time()
                self.ev("restarting flowgraph (restart #%d)" % self.restarts)
                self.start_fg()

    def switch_rate(self, rate):
        """(v27) Stop the flowgraph and start the copy for `rate` (asked for by the app, which keeps running and
        has already closed its connections to the flowgraph ports)."""
        with self.switch_lock:
            if rate not in self.copies:
                self.ev("ERROR: the app asked for %s, but there is no flowgraph copy for it (have: %s)"
                        % (mode_text(rate), ", ".join(mode_text(r) for r in mode_ladder(self.copies)) or
                           "none - not started with --adaptive-rate"))
                return
            t0 = time.time()
            self.switching = True
            try:
                old = self.fg
                self.ev("RATE-SWITCH %s -> %s (asked for by the app): stopping the flowgraph"
                        % (mode_text(self.cur_rate or (0, 1)), mode_text(rate)))
                if old is not None and old.poll() is None:
                    try:
                        old.terminate()
                        old.wait(5)
                    except Exception:
                        try:
                            old.kill()
                            old.wait(5)
                        except Exception:
                            pass
                time.sleep(0.3)                     # let the SDR connection close before the new flowgraph opens it
                if self.stop.is_set():
                    return
                self.script = self.copies[rate]
                self.fg_rates = dict(self.copy_rates[rate])
                self.cur_rate = rate
                self.rate_switches += 1
                self.start_fg()
                self.ev("RATE-SWITCH: flowgraph for %s started (%.1f s after the request; switch #%d)"
                        % (mode_text(rate), time.time() - t0, self.rate_switches))
            finally:
                self.switching = False

    def switch_role(self, role, rate):
        """(v34) Stop the flowgraph and start it again with the frequencies of `role` (failover), in mode `rate`."""
        with self.switch_lock:
            if self.copies and rate not in self.copies:
                self.ev("ERROR: the app asked for the %s role at %s, but there is no flowgraph copy for that mode "
                        "(have: %s)" % (role, mode_text(rate), ", ".join(mode_text(r) for r in mode_ladder(self.copies))))
                return
            t0 = time.time()
            self.switching = True
            try:
                old = self.fg
                tx, rx = self.role_freqs(role)
                self.ev("ROLE-SWITCH %s -> %s at %s (asked for by the app): stopping the flowgraph; new frequencies "
                        "TX %.3f GHz / RX %.3f GHz" % (self.cur_role, role, mode_text(rate), tx / 1e9, rx / 1e9))
                if old is not None and old.poll() is None:
                    try:
                        old.terminate()
                        old.wait(5)
                    except Exception:
                        try:
                            old.kill()
                            old.wait(5)
                        except Exception:
                            pass
                time.sleep(0.3)
                if self.stop.is_set():
                    return
                self.cur_role = role
                if self.copies:
                    self.script = self.copies[rate]
                    self.fg_rates = dict(self.copy_rates[rate])
                    self.cur_rate = rate
                self.role_switches += 1
                self.start_fg()
                self.ev("ROLE-SWITCH: flowgraph started as %s (%.1f s after the request; role switch #%d)"
                        % (role, time.time() - t0, self.role_switches))
            finally:
                self.switching = False

    # ------------------------------------------------------------------ SDR ping
    def _sdr_back_restart(self, back_t):
        """(v38, 27 Nov) the SDR was off the network and is back.  A flowgraph started before it was fully up (the
        restarts go on every 10 s meanwhile) can run with a receiver that decodes nothing: once the SDR has been
        reachable for SDR_SETTLE_S, restart the flowgraph once more if it was started before that"""
        time.sleep(SDR_SETTLE_S)
        if self.stop.is_set() or self.switching or self.fg_fault is not None:
            return
        if self.fg is None or self.fg.poll() is not None or self.fg_started >= back_t:
            return                                   # not running (the normal restart follows) / started after it
        self.ev("SDR back: the flowgraph was started before the SDR was up again - restarting it once so the SDR "
                "is set up afresh")
        self.fg_fault = time.time() - FG_FAULT_WAIT

    def ping_loop(self):
        ip = self.a.sdr_ip
        if sys.platform == 'win32':
            cmd = ["ping", "-n", "1", "-w", "1000", ip]
            flags = 0x08000000      # CREATE_NO_WINDOW
        else:
            cmd = ["ping", "-c", "1", "-W", "1", ip]
            flags = 0
        ok = fail = 0
        worst = 0.0
        down_since = None
        last_sum = time.time()
        with open(os.path.join(self.dir, "ping.log"), "w", encoding="utf-8") as f:
            while not self.stop.is_set():
                t0 = time.time()
                try:
                    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=3,
                                       creationflags=flags)
                    good = r.returncode == 0 and b"TTL" in r.stdout.upper()
                except Exception:
                    good = False
                dt = time.time() - t0
                stamp = datetime.datetime.now().strftime("%H:%M:%S")
                if good:
                    ok += 1
                    worst = max(worst, dt)
                    if down_since is not None:
                        self.ev("SDR %s reachable again after %.1f s" % (ip, time.time() - down_since))
                        if time.time() - down_since > 10.0:
                            threading.Thread(target=self._sdr_back_restart, args=(time.time(),),
                                             daemon=True).start()
                        down_since = None
                    if dt > 0.2:
                        f.write("%s slow reply %.0f ms\n" % (stamp, dt * 1000))
                else:
                    fail += 1
                    f.write("%s NO REPLY\n" % stamp)
                    if down_since is None:
                        down_since = time.time()
                        self.ev("SDR %s NOT RESPONDING to ping" % ip)
                f.flush()
                if time.time() - last_sum > 10:
                    f.write("%s summary: %d ok, %d failed, slowest %.0f ms\n" % (stamp, ok, fail, worst * 1000))
                    ok = fail = 0
                    worst = 0.0
                    last_sum = time.time()
                time.sleep(max(0.0, 1.0 - (time.time() - t0)))

    # ------------------------------------------------------------------ app
    def start_app(self):
        if self.a.test:
            cmd = [sys.executable, "-u", os.path.join(HERE, "linktest.py"), "--role", self.a.role, "--node", self.a.node]
        else:
            script = "hub.py" if self.a.role == 'hub' else "file_whatsappRING3.py"
            cmd = [sys.executable, "-u", os.path.join(HERE, script)]
            if self.a.role == 'node':
                cmd += ["--node", self.a.node]
            if self.a.auto_gain:
                cmd += ["--auto-gain"]
            if getattr(self, 'levels_added', False):
                cmd += ["--watch-levels"]
            if getattr(self.a, 'failover', False):
                cmd += ["--failover"]                       # (v34)
                if self.e_start_role:
                    cmd += ["--start-role", self.e_start_role]   # the flowgraph started with these frequencies
                if self.a.role == 'node' and getattr(self, 'levels_added', False):
                    cmd += ["--hub-auto-gain"]              # its copies have the gain control (acting hub)
                if getattr(self.a, 'auto_hub', False):
                    cmd += ["--auto-hub"]                   # (v35)
            if getattr(self, 'pilot_added', False):
                cmd += ["--pilot"]                          # (v36) the flowgraph publishes per-frame SNR on :5558
                if getattr(self.a, 'pilot_no_gate', False):
                    cmd += ["--pilot-no-gate"]
            if self.adaptive_on:
                cmd += ["--adaptive-rate", "--rates", ",".join(mode_arg(m) for m in mode_ladder(self.copies))]
            if self.a.role == 'hub' and getattr(self.a, 'nodes', None):
                cmd += ["--nodes", self.a.nodes]            # (v37)
        if getattr(self.a, 'packing', 'on') == 'off':
            cmd += ["--no-packing"]                         # (v38) the QPSK copies keep 60-byte packets
        if getattr(self.a, 'rate_policy', 'fast') == 'careful':
            cmd += ["--rate-policy", "careful"]             # (v38) the hub climbs only on nearly loss-free links
        if (getattr(self.a, 'name', "") or "").strip():
            cmd += ["--name", self.a.name.strip()]          # (v38, 27 Nov) the user name
        cmd += ["--log", os.path.join(self.dir, "protocol.log")] + self.rate_args() + self.app_args
        self.ev("starting app: %s" % " ".join(cmd))
        # (v34) SDR_LAUNCHER tells the app that this launcher restarts its flowgraph when it asks (ROLE-SWITCH)
        env = dict(os.environ, SDR_LAUNCHER="1")
        if self.a.role == 'hub' and self.a.rx_gain_mode == 'manual' and not self.a.auto_gain:
            env['SDR_RX_GAIN_FIXED'] = "1"     # (v37, 2026-11-20) the hub app skips the 'settle' pauses (hub.py)
            self.ev("hub RX gain fixed: the app polls the nodes without 'settle' pauses")
        self.app = subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
                                    env=env)
        threading.Thread(target=self._pump, args=(self.app, os.path.join(self.dir, "app_console.log"), "app", True),
                         daemon=True).start()

    def rate_args(self):
        """(v26) The app must use the flowgraph's rates: read them from the copy that runs and pass them on
        (unless given explicitly after --)."""
        out = []
        r = getattr(self, 'fg_rates', {}) or {}
        for opt, key in (("--samp-rate", "samp_rate"), ("--sps", "sps"), ("--usrp-rate", "usrp_rate"),
                         ("--tx-buffer", "tx_buffer"), ("--rx-buffer", "rx_buffer"), ("--bps", "bps")):
            v = r.get(key)
            if v and opt not in self.app_args:
                out += [opt, str(int(v))]
        return out

    def cpu_loop(self):
        """CPU use of the flowgraph and the app, every 10 s into cpu.log, every 60 s into station.log: whether
        this PC keeps up (GNU Radio uses several cores; 100 % = one core)."""
        last = {}
        n = 0
        with open(os.path.join(self.dir, "cpu.log"), "w", encoding="utf-8") as f:
            f.write("CPU use in %% of one core (%d cores)\n" % (os.cpu_count() or 0))
            while not self.stop.is_set():
                time.sleep(10.0)
                now = time.time()
                parts = []
                for name, proc in (("flowgraph", self.fg), ("app", self.app)):
                    c = proc_cpu_seconds(proc)
                    if c is None:
                        continue
                    key = (name, proc.pid)
                    if key in last:
                        c0, t0 = last[key]
                        parts.append("%s %.0f%%" % (name, 100.0 * (c - c0) / max(1e-3, now - t0)))
                    last[key] = (c, now)
                if not parts:
                    continue
                line = "cpu: " + ", ".join(parts)
                f.write("%s %s\n" % (datetime.datetime.now().strftime("%H:%M:%S"), line))
                f.flush()
                n += 1
                if n % 6 == 1:
                    self.ev(line + " (of one core; %d cores)" % (os.cpu_count() or 0))

    # ------------------------------------------------------------------ run
    def preflight(self):
        """Catch the set-up mistakes that cost us time before: wrong Python, stale files, SDR unreachable."""
        mods = "'gnuradio','zmq','cryptography'" + ("" if self.a.test else ",'PyQt5'")
        code = ("import importlib\nm=[]\nfor n in (" + mods + "):\n"
                " try: importlib.import_module(n)\n except Exception: m.append(n)\nprint('MISSING:' + ','.join(m))\n"
                + VERSIONS_CODE)
        try:
            r = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=90)
            outtxt = r.stdout.decode(errors="replace")
            self.versions = [l.strip()[len("VERSION:"):] for l in outtxt.splitlines() if l.strip().startswith("VERSION:")]
            lines = [l.strip() for l in outtxt.splitlines() if l.strip().startswith("MISSING:")]
            if lines:
                missing = [m for m in lines[-1][len("MISSING:"):].split(",") if m]
            else:
                missing = []
                self.ev("WARNING: could not check the Python modules (%s) - continuing"
                        % r.stdout.decode(errors="replace").strip()[-200:])
        except Exception as e:
            missing = []
            self.ev("WARNING: could not check the Python modules (%s) - continuing" % e)
        if missing:
            self.ev("ERROR: this Python (%s) is missing: %s. Start run_station.py from the radioconda prompt "
                    "(the Python that runs GNU Radio)." % (sys.executable, ", ".join(missing)))
            return False
        need = ["sdr_link.py"] + (["linktest.py"] if self.a.test else
                                  ["chat_ui.py", "hub.py" if self.a.role == 'hub' else "file_whatsappRING3.py"])
        gone = [n for n in need if not os.path.exists(os.path.join(HERE, n))]
        if gone:
            self.ev("ERROR: %s missing next to run_station.py (copy the whole %s folder)"
                    % (", ".join(gone), os.path.basename(HERE)))
            return False
        lib = os.path.join(HERE, "sdr_link.py")
        import hashlib
        with open(lib, "rb") as f:
            self.ev("sdr_link.py build %s - must be the same on every PC" % hashlib.sha256(f.read()).hexdigest()[:6])
        self.sdr_reachable = self._ping_once()
        if not self.sdr_reachable:
            self.ev("WARNING: the SDR at %s does not answer ping. Check its Ethernet cable / IP address "
                    "(continuing anyway)." % self.a.sdr_ip)
        return True

    def _ping_once(self):
        if sys.platform == 'win32':
            cmd, flags = ["ping", "-n", "1", "-w", "1000", self.a.sdr_ip], 0x08000000
        else:
            cmd, flags = ["ping", "-c", "1", "-W", "1", self.a.sdr_ip], 0
        try:
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=3, creationflags=flags)
            return r.returncode == 0 and b"TTL" in r.stdout.upper()
        except Exception:
            return False

    def run(self):
        self.ev("station %s, python %s, %s" % (self.name, sys.version.split()[0], sys.platform))
        if self.a.tx_freq is not None or self.a.rx_freq is not None:
            # (v38, 27 Nov) frequencies given by hand (launcher.py "Other frequencies", the Wi-Fi fallback)
            g = lambda hz: ("%.4f" % (hz / 1e9)).rstrip("0").rstrip(".") if hz is not None else "as --band"
            self.ev("frequencies set by hand (--tx-freq / --rx-freq): this station sends %s GHz, listens %s GHz"
                    % (g(self.a.tx_freq), g(self.a.rx_freq)))
        else:
            self.ev("frequencies %s" % band_text(getattr(self.a, 'band', 'mobile')))
        if getattr(self, 'gain_note', None):
            self.ev(self.gain_note)                  # (v37, 2026-11-20) fixed hub gain chosen by default
        if not self.preflight():
            self.bundle()
            return 2
        if not os.path.exists(self.a.flowgraph):
            self.ev("ERROR: %s not found - open tranceiver23.grc in GRC and press Generate (F5)" % self.a.flowgraph)
            return 2
        fg_dir = os.path.dirname(self.a.flowgraph)
        try:
            with open(self.a.flowgraph, "rb") as f:
                fg_raw = f.read()
            fg_code = fg_raw.decode("utf-8", "replace")
            self.ev("flowgraph %s: %s" % (self.a.flowgraph, describe_flowgraph(fg_code, fg_raw)))
            here = os.path.join(HERE, "tranceiver.py")
            if os.path.basename(self.a.flowgraph) == KNOWN_GOOD_NAME and os.path.exists(here) and \
                    _md5(here) != KNOWN_GOOD_MD5:
                self.ev("NOTE: tranceiver.py here is not the one that worked (md5 %s, probably regenerated in GRC) - "
                        "running %s instead" % (_md5(here), KNOWN_GOOD_NAME))
            for w in flowgraph_warnings(fg_code):
                self.ev("WARNING: " + w)
        except OSError:
            pass
        for fn in sorted(os.listdir(fg_dir)):
            grc = os.path.join(fg_dir, fn)
            if fn.startswith("tranceiver") and fn.endswith(".grc") and \
                    os.path.getmtime(grc) > os.path.getmtime(self.a.flowgraph) + 1:
                # (v25) on 2026-10-08 the .grc was saved after the tranceiver.py that worked was generated, with
                # changes nobody tested (MMSE resampler, 20 MHz bandwidth): do not suggest regenerating
                self.ev("note: %s was saved after %s was generated, so the two may differ. The launcher runs %s "
                        "(the generated file). Only press Generate in GRC if you changed the .grc on purpose and "
                        "want to test that change." % (fn, os.path.basename(self.a.flowgraph),
                                                       os.path.basename(self.a.flowgraph)))
        # (--auto-gain: the flowgraph starts in its own gain mode; the hub app switches the RX to manual gain
        #  once its gain control works, and back to this mode whenever automatic gain cannot work)
        self.fg_rates = {}
        try:
            self.script = self.fg_script()
        except FatalSetup as e:
            self.ev("ERROR: %s" % e)
            self.bundle()
            return 2
        except Exception as e:
            self.ev("WARNING: could not prepare a copy of the flowgraph (%s) - running %s unchanged (no level "
                    "output, no automatic gain, gain mode as set in GRC)" % (e, os.path.basename(self.a.flowgraph)))
            self.script = self.a.flowgraph
            self.levels_added = self.mode_patched = False
            self.fg_args = None
            if self.a.samp_rate or self.a.tx_buffer or self.a.rx_buffer or self.a.adaptive_rate or \
                    self.a.modulation != "bpsk":
                self.ev("ERROR: --samp-rate / buffer sizes / --adaptive-rate / --modulation need the flowgraph copy - "
                        "not starting")
                self.bundle()
                return 2
        if self.copies:
            if not self.levels_added:
                # the app sees a flowgraph restart in the level output; without it every switch would take 25 s
                self.ev("WARNING: --adaptive-rate needs the level output, which could not be added - this station "
                        "runs at a fixed %g kS/s (the hub will not switch the network while it is there)"
                        % (self.start_mode[0] / 1e3))
            elif len(self.copies) < 2:
                self.ev("WARNING: --adaptive-rate: only one rate is usable - running at a fixed rate")
            else:
                self.adaptive_on = True
        if self.mode_patched:
            self.ev("RX gain mode forced to '%s' (%s)" % (self.a.rx_gain_mode, os.path.basename(self.script)))
        if self.levels_added:
            self.ev("%s added to %s" % ("level output and gain control" if self.a.auto_gain else "level output",
                                        os.path.basename(self.script)))
        self.write_sysinfo()
        try:
            import shutil
            shutil.copyfile(self.script, os.path.join(self.dir, "flowgraph_used.py"))
            if self.adaptive_on:
                for r, path in self.copies.items():
                    shutil.copyfile(path, os.path.join(self.dir, "flowgraph_used_%s.py" % mode_arg(r)))
        except Exception:
            pass
        if self.sdr_reachable:
            self.write_sdr_info("start")           # before the flowgraph opens the SDR
        else:
            try:
                with open(os.path.join(self.dir, "sdr_info_start.txt"), "w", encoding="utf-8") as f:
                    f.write("skipped: the SDR at %s did not answer ping before the start\n" % self.a.sdr_ip)
            except OSError:
                pass
        threading.Thread(target=self.ping_loop, daemon=True).start()
        threading.Thread(target=self.cpu_loop, daemon=True).start()
        self.start_fg()
        time.sleep(self.a.fg_startup)          # let the flowgraph bind its ZMQ ports and open the SDR
        threading.Thread(target=self.watch_fg, daemon=True).start()
        self.start_app()
        try:
            last_zip = time.time()
            zip_every = 60.0
            while self.app.poll() is None:
                time.sleep(0.5)
                if time.time() - last_zip > zip_every:      # keep a fresh zip even if this window gets killed
                    t0 = time.time()
                    self.bundle(quiet=True)
                    last_zip = time.time()
                    # big logs after hours of traffic: zip less often, so it never competes with the radio
                    zip_every = max(60.0, 30.0 * (last_zip - t0))
            self.ev("app exited (code %d)" % self.app.returncode)
        except KeyboardInterrupt:
            self.ev("Ctrl+C - stopping")
        finally:
            try:
                self.shutdown()
            except KeyboardInterrupt:
                pass
            try:
                if self.sdr_reachable:
                    self.write_sdr_info("end")     # the SDR's settings as the session left them
            except BaseException:
                pass
            self.bundle()
        return 0

    def shutdown(self):
        self.stop.set()
        for proc in (self.app, self.fg):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(5)
                except Exception:
                    proc.kill()
        time.sleep(1.0)

    # ------------------------------------------------------------------ diagnostics
    def write_sysinfo(self):
        """Everything about this PC and its setup that might explain a problem (sysinfo.txt, network.txt)."""
        import hashlib
        lines = ["station        %s" % self.name, "started        %s" % self.stamp,
                 # (v36) this PC's clock: the logs carry local time only; the clocks of the PCs differ (triage.py
                 # estimates the difference from the polls)
                 "clock          %s local, UTC%s, %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), time.strftime("%z"),
                                                       time.tzname[time.localtime().tm_isdst > 0]),
                 "command        %s" % " ".join(sys.argv), "python exe     %s" % sys.executable,
                 "run_station    %s" % os.path.abspath(__file__), "app args       %s" % " ".join(self.app_args)]
        lines += ["version        %s" % v for v in getattr(self, 'versions', [])]
        for label, path in (("sdr_link.py", os.path.join(HERE, "sdr_link.py")), ("flowgraph", self.a.flowgraph),
                            ("hub.py", os.path.join(HERE, "hub.py")), ("chat_ui.py", os.path.join(HERE, "chat_ui.py")),
                            ("file_whatsappRING3.py", os.path.join(HERE, "file_whatsappRING3.py"))):
            try:
                with open(path, "rb") as f:
                    h = hashlib.sha256(f.read()).hexdigest()[:6]
                lines.append("%-14s %s  build %s  modified %s" % (label, path, h, time.strftime(
                    "%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(path)))))
            except OSError:
                lines.append("%-14s %s  (missing)" % (label, path))
        lines.append("settings       sdr-ip %s, band %s, tx %s, rx %s, auto-gain %s, rx-gain-mode %s, rx-gain %s, "
                     "tx-atten %s"
                     % (self.a.sdr_ip, getattr(self.a, 'band', 'mobile'), self.a.tx_freq, self.a.rx_freq,
                        self.a.auto_gain, self.a.rx_gain_mode,
                        self.a.rx_gain, self.a.tx_atten))
        lines.append("speed          --samp-rate %s --modulation %s --tx-buffer %s --rx-buffer %s --frame-stats %s; "
                     "flowgraph copy runs %s" % (self.a.samp_rate, self.a.modulation, self.a.tx_buffer,
                                                 self.a.rx_buffer, self.a.frame_stats, getattr(self, 'fg_rates', {})))
        lines.append("receiver       --rx-mf %s --gr-sync %s --packing %s --rate-policy %s" % (
            getattr(self.a, 'rx_mf', None), getattr(self.a, 'gr_sync', None), getattr(self.a, 'packing', 'on'),
            getattr(self.a, 'rate_policy', 'fast')))
        lines.append("adaptive rate  %s%s" % (
            "ON, ladder %s, start %s" % (", ".join(mode_text(m) for m in mode_ladder(self.copies)),
                                         mode_text(self.start_mode)) if self.adaptive_on else "off",
            "" if self.adaptive_on or not self.a.adaptive_rate else " (asked for, but not possible - see station.log)"))
        lines.append("cores          %s" % os.cpu_count())
        try:
            with open(os.path.join(self.dir, "sysinfo.txt"), "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except OSError:
            pass

        def net():
            cmd = ["ipconfig", "/all"] if sys.platform == 'win32' else ["ip", "addr"]
            try:
                with open(os.path.join(self.dir, "network.txt"), "w", encoding="utf-8") as f:
                    f.write(_run_quiet(cmd, 15))
            except OSError:
                pass
        threading.Thread(target=net, daemon=True).start()

    def write_sdr_info(self, tag):
        """The SDR's own view (iio_info: firmware, gain mode, gains, rates) - only while nothing streams."""
        exe = find_iio_info()
        path = os.path.join(self.dir, "sdr_info_%s.txt" % tag)
        try:
            with open(path, "w", encoding="utf-8") as f:
                if exe is None:
                    f.write("iio_info not found (it comes with libiio; not needed to run)\n")
                else:
                    f.write(_run_quiet([exe, "-u", "ip:%s" % self.a.sdr_ip], 8))
        except OSError:
            pass

    def write_summary(self):
        """summary.txt: the counts and lines that matter most, so a zip can be read in a minute."""
        import re
        out = ["Summary of %s (%s) written %s" % (self.name, self.stamp, time.strftime("%H:%M:%S")), ""]
        texts = {}
        for fn in ("station.log", "flowgraph.log", "protocol.log"):
            try:
                with open(os.path.join(self.dir, fn), "r", encoding="utf-8", errors="replace") as f:
                    texts[fn] = f.read().splitlines()
            except OSError:
                texts[fn] = []
        for fn, label, pat in SUMMARY_PATTERNS:
            rx = re.compile(pat)
            hits = [l for l in texts[fn] if rx.search(l)]
            out.append("%-48s %5d   (%s)" % (label, len(hits), fn))
            if hits and label in ("warnings / errors", "IIO stream errors", "internal errors", "tracebacks"):
                out.extend("      " + h[:220] for h in hits[:5])
        proto = texts["protocol.log"]
        start = [l for l in proto if " START " in l]
        out += ["", "app start:", "  " + (start[0][:300] if start else "(no START line)")]
        keep = [l for l in proto if any(k in l for k in ("[Gain]", "[Link]", "[Version]", "[Radio]", "self-test",
                                                         "RX gain mode", "is online", "is offline", "restarted",
                                                         "[Rate]"))]
        out += ["", "network / gain / link messages (first 60):"] + ["  " + l[:260] for l in keep[:60]]
        try:
            with open(os.path.join(self.dir, "protocol_crash.txt"), "r", encoding="utf-8", errors="replace") as f:
                crash = f.read().splitlines()[1:]
        except OSError:
            crash = []
        if any(l.strip() for l in crash):
            out += ["", "CRASH / HANG DUMP (protocol_crash.txt, first 40 lines):"] + ["  " + l[:200] for l in crash[:40]]
        xfer = [l for l in proto if re.search(r"TX-END|RX-DONE|FILE-SAVED|FILE-PACKED|TX-CANCEL|RX-CANCEL|RX-IDLE-DROP|"
                                              r"TX-TIMEOUT|refused to send", l)
                and not re.search(r"(TX-END|RX-DONE) \S+ ctl ", l)]
        out += ["", "transfers (first 60, control traffic left out):"] + ["  " + l[:300] for l in xfer[:60]]
        rate = [l for l in proto if re.search(r"RATE-(ANNOUNCE|GO |SWITCH|CANCEL|SCAN|REQUEST)|RATE: |blocked for", l)]
        rate += [l for l in texts["station.log"] if "RATE-SWITCH" in l]
        if rate or self.adaptive_on:
            out += ["", "adaptive rate (%d switches by the launcher; first 60 rate events):" % self.rate_switches]
            out += ["  " + l[:300] for l in rate[:60]]
            stats = [l for l in proto if "RATE-STATS" in l]
            out += ["", "last link statistics the hub decided on (RATE-STATS, last 6):"] + \
                   ["  " + l[:600] for l in stats[-6:]]
        fo = [l for l in proto if "FAILOVER" in l and "HINF from E accepted" not in l]
        fo += [l for l in texts["station.log"] if "ROLE-SWITCH" in l]
        if fo:
            # (v34) the failover story of this station, in order (docs/FAILOVER.md section 7 explains each line)
            out += ["", "failover (%d role switches by the launcher; first 80 FAILOVER lines):" % self.role_switches]
            out += ["  " + l[:300] for l in fo[:80]]
        ah = [l for l in proto if "AUTOHUB" in l or "SNIFF" in l or "ENGINE " in l]
        if ah:
            # (v35) the automatic hub choice: rounds, listening turns, link tables, decisions (docs/AUTOHUB.md 8)
            out += ["", "auto hub (first 60 and last 60 AUTOHUB / SNIFF lines):"]
            out += ["  " + l[:400] for l in (ah if len(ah) <= 120 else ah[:60] + ["  ..."] + ah[-60:])]
        pil = [l for l in proto if "PILOT" in l] + [l for l in texts["flowgraph.log"] if "pilot estimator" in l]
        if pil:
            # (v36) per-link SNR from the pilots (docs/PILOT.md 7)
            out += ["", "pilot SNR (first 40 and last 40 PILOT lines, then the flowgraph's estimator lines):"]
            pl = [l for l in proto if "PILOT" in l]
            out += ["  " + l[:400] for l in (pl if len(pl) <= 80 else pl[:40] + ["  ..."] + pl[-40:])]
            fl = [l for l in texts["flowgraph.log"] if "pilot estimator" in l]
            out += ["  " + l[:400] for l in fl[:3] + (["  ..."] + fl[-6:] if len(fl) > 9 else fl[3:])]
        fs = [l for l in texts["flowgraph.log"] if "frame stats" in l]
        if fs:
            out += ["", "frame statistics (last 12, from flowgraph.log):"] + ["  " + l[:200] for l in fs[-12:]]
        try:
            with open(os.path.join(self.dir, "cpu.log"), "r", encoding="utf-8", errors="replace") as f:
                cpu = f.read().splitlines()
            out += ["", "CPU (cpu.log, first line and last 6):"] + ["  " + l for l in cpu[:1] + cpu[max(1, len(cpu) - 6):]]
        except OSError:
            pass
        health = [l for l in proto if "HEALTH" in l]
        out += ["", "last HEALTH lines:"] + ["  " + l[:1200] for l in health[-6:]]
        try:
            with open(os.path.join(self.dir, "summary.txt"), "w", encoding="utf-8") as f:
                f.write("\n".join(out) + "\n")
        except OSError:
            pass

    def bundle(self, quiet=False):
        try:
            self.write_summary()
        except Exception:
            pass
        zpath = os.path.join(HERE, "logs", "diag_%s_%s.zip" % (self.name, self.stamp))
        tmp = zpath + ".tmp"
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                for fn in sorted(os.listdir(self.dir)):
                    z.write(os.path.join(self.dir, fn), fn)
                # (v36, 2026-11-03) the failover state as the run left it (term, succession list, pinned key
                # fingerprint) - never the private keys (failover_state/key_*.pem stay on the PC).  The flowgraph
                # copies are in the run folder already (flowgraph_used*.py)
                fo_dir = os.path.join(HERE, "failover_state")
                if os.path.isdir(fo_dir):
                    for fn in sorted(os.listdir(fo_dir)):
                        if fn.endswith(".json"):
                            try:
                                z.write(os.path.join(fo_dir, fn), "failover_state/" + fn)
                            except OSError:
                                pass
            os.replace(tmp, zpath)
        except Exception as e:
            say("[station] could not write %s: %s" % (zpath, e))
            return
        if not quiet:
            say("\n[station] Diagnostics saved to:\n    %s\n  Upload this file (one per PC). If this window"
                  " was closed early, the zip from the last minute is there too." % zpath)


def main():
    argv = sys.argv[1:]
    app_args = []
    if "--" in argv:
        i = argv.index("--")
        argv, app_args = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("role", choices=["hub", "node"])
    ap.add_argument("--node", default=None, help="node letter (required for role node)")
    ap.add_argument("--sdr-ip", default="192.168.1.10")
    ap.add_argument("--tx-freq", type=float, default=None)
    ap.add_argument("--rx-freq", type=float, default=None)
    ap.add_argument("--flowgraph", default=None,
                    help="the python file GRC generated from tranceiver23.grc (default: tranceiver.py in this "
                         "folder, or else in a sibling folder such as ..\\v23)")
    ap.add_argument("--fg-startup", type=float, default=4.0, help="seconds to wait before starting the app")
    ap.add_argument("--no-restart", action="store_true")
    ap.add_argument("--name", default="",
                    help="(v38) this station's user name, shown to the others as 'Name (A)'; unique in the network "
                         "(letters, digits, space . _ -, at most 16 characters)")
    ap.add_argument("--nodes", default=None,
                    help="(v37) hub: the nodes taking part, e.g. A,B - the hub looks for them every few seconds "
                         "(a node started late joins quickly) and for the other letters only now and then")
    ap.add_argument("--test", action="store_true",
                    help="run linktest.py instead of the app (hub: --node = which node to test)")
    g = ap.add_argument_group("radio settings (default: whatever the flowgraph has)")
    g.add_argument("--auto-gain", action="store_true",
                   help="hub: the hub app sets the RX gain for each node before it answers")
    g.add_argument("--rx-gain-mode", choices=["manual", "slow_attack", "fast_attack", "hybrid"])
    g.add_argument("--rx-gain", type=float, help="RX gain in dB, used in manual mode (0..71)")
    g.add_argument("--tx-atten", type=float, help="TX attenuation in dB (0..89); raise it on nodes close to the hub")
    g.add_argument("--agc-max-gain", type=float, help="digital AGC max gain (flowgraph default 2)")
    g.add_argument("--agc-rate", type=float, help="digital AGC rate (flowgraph default 1e-4)")
    g.add_argument("--band", choices=sorted(BANDS), default="mobile",
                   help="(v38) frequencies, the SAME on every PC: mobile = hub TX 3.4 / RX 1.8 GHz (as run since "
                        "October); ism = hub TX 2.4245 / RX 2.4775 GHz (the licence-exempt 2.4 GHz band)")
    g = ap.add_argument_group("speed (v26) - use the SAME values on every PC")
    g.add_argument("--samp-rate", type=int, choices=RATES,
                   help="baseband sample rate: 48000 (as tested), 96000, 192000, 384000 or 768000. 4 samples per "
                        "symbol, so the bit rate is a quarter of it. The launcher adapts the flowgraph copy and tells "
                        "the app")
    g.add_argument("--tx-buffer", type=int, help="Pluto TX buffer in samples (flowgraph: 32768); smaller = less "
                                                  "delay at the end of every burst at high rates, e.g. 16384")
    g.add_argument("--rx-buffer", type=int, help="Pluto RX buffer in samples (flowgraph: 32768)")
    g.add_argument("--rx-mf", action="store_true",
                   help="(v31 experiment, did NOT work on the SDRs on 2026-10-15 - do not use) BPSK: matched filter + "
                        "Gardner timing in the receiver")
    g.add_argument("--gr-sync", action="store_true",
                   help="use GNU Radio's correlate_access_code_bb_ts as generated (before 2026-10-13) instead of "
                        "the fixed-length packet sync")
    g.add_argument("--frame-stats", action="store_true",
                   help="count frames detected / passing the CRC every 10 s (flowgraph.log) - for link tests")
    g.add_argument("--rate-policy", choices=["fast", "careful"], default="fast",
                   help="(v38, hub) fast: climb whenever every node answers its polls, a trial at the new mode decides "
                        "by goodput; careful: climb only on nearly loss-free links (v37)")
    g.add_argument("--packing", choices=["on", "off"], default="on",
                   help="(v38) on: the QPSK modes send up to 4 chunks under one header in 204-byte radio packets "
                        "(a third more data per second); off: 60-byte packets as in BPSK. The SAME on every PC")
    g.add_argument("--modulation", choices=["bpsk", "qpsk"], default="bpsk",
                   help="(v28) bpsk (as tested) or qpsk: twice the speed at the same rate and bandwidth, needs about "
                        "3 dB more signal. The SAME on every PC")
    g = ap.add_argument_group("hub failover (v34) - use it on EVERY PC, or on none")
    g.add_argument("--failover", action="store_true",
                   help="if the hub fails, a node takes over the hub role (it restarts its flowgraph with the hub "
                        "frequencies) and gives it back when the hub returns. See docs/FAILOVER.md")
    g.add_argument("--new-session", action="store_true",
                   help="(v38, hub with --failover) a new session, no node runs the network: the hub starts at once "
                        "instead of listening up to ~80 s for an acting hub. Leave it out when you restart the hub "
                        "during a failover test (if given anyway, the higher-term hub wins and the other steps down)")
    g.add_argument("--auto-hub", action="store_true",
                   help="(v35, with --failover, on EVERY PC; the hub also needs --auto-gain) the network measures "
                        "the links between all stations now and then (short listening turns) and moves the hub role "
                        "to the best-placed station. See docs/AUTOHUB.md")
    g.add_argument("--pilot", action="store_true",
                   help="(v36, on EVERY PC) every flowgraph copy measures each received frame's SNR from the symbols "
                        "every frame starts with (pilots), the app shows the SNR of every link in both directions, "
                        "logs it, and with --adaptive-rate does not try a faster mode the SNR says cannot work. "
                        "See docs/PILOT.md")
    g.add_argument("--pilot-no-gate", action="store_true",
                   help="(v36) like --pilot, but the hub does not use the SNR to skip faster modes (every mode is "
                        "tried as in v35: frame loss at every SNR, for the calibration of docs/PILOT.md 9)")
    g = ap.add_argument_group("adaptive rate (v27) - use it on EVERY PC, or on none")
    g.add_argument("--adaptive-rate", action="store_true",
                   help="the hub switches the whole network between the rates (faster while every link is clean, "
                        "slower when one gets bad); the launcher restarts the flowgraph for every switch. Starts at "
                        "--samp-rate (default: the lowest of --rates)")
    g.add_argument("--rates", default=",".join(str(r) for r in RATES),
                   help="rates the network may use, e.g. 48000,96000,192000 (default: all five). (v29) A q after a "
                        "rate means QPSK, a b BPSK; without a letter it is --modulation. Example: "
                        "48000,96000,192000,384000,768000,768000q. The same list on every PC")
    a = ap.parse_args(argv)
    ROLE_FREQ.update(BANDS[a.band])                         # (v38) before anything reads the role frequencies
    try:
        # (v29) modes: 96000 (the --modulation), 96000b (BPSK), 96000q (QPSK)
        a.modes = sorted({parse_mode(x, 2 if a.modulation == "qpsk" else 1)
                          for x in a.rates.replace(" ", "").split(",") if x})
    except ValueError as e:
        ap.error("--rates: %s (comma-separated, e.g. 48000,96000,192000 or 384000,768000,768000q)" % e)
    if not a.modes:
        ap.error("--rates: give at least one rate")
    a.rates = sorted({m[0] for m in a.modes})
    for b in (a.tx_buffer, a.rx_buffer):
        if b is not None and not (1024 <= b <= 1048576):
            ap.error("buffer sizes must be 1024 .. 1048576 samples")
    if a.role == "node" and not a.node:
        ap.error("role node needs --node A/B/C/D")
    if a.nodes:
        a.nodes = a.nodes.replace(" ", "").upper()
        bad = [x for x in a.nodes.split(",") if x not in ("A", "B", "C", "D")]
        if bad or not a.nodes:
            ap.error("--nodes: node letters separated by commas, e.g. --nodes A,B (not %s)" % ",".join(bad))
        if a.role != "hub":
            ap.error("--nodes is for the hub (the nodes need nothing)")
    if a.test and not a.node:
        ap.error("--test needs --node (on the hub: the node to test)")
    if a.auto_gain and (a.role != "hub" or a.test):
        ap.error("--auto-gain is for the hub (and not with --test)")
    if getattr(a, 'pilot_no_gate', False):
        a.pilot = True                                      # (v36) --pilot-no-gate = --pilot without the rate gate
    if a.auto_hub and not a.failover:
        ap.error("--auto-hub needs --failover (the hub role moves with the failover machinery), on every PC")
    if a.auto_hub and a.role == "hub" and not a.auto_gain:
        ap.error("--auto-hub on the hub needs --auto-gain too: the hub's automatic gain measures the hub's own "
                 "links (python run_station.py hub --auto-gain --failover --auto-hub)")
    gain_note = None
    if a.role == "hub" and not a.auto_gain and not a.failover and not a.test:
        # (v37, 2026-11-20) the hub's receiver needs a FIXED gain: with the Pluto's automatic gain (fast_attack, up
        # to 70 dB) the hub decoded nothing on 2026-11-20 13:17. A forgotten option must not break a demonstration.
        if a.rx_gain_mode is None:
            a.rx_gain_mode = "manual"
            if a.rx_gain is None:
                a.rx_gain = 50.0
                gain_note = "hub: no --rx-gain-mode given - using a fixed RX gain of 50 dB (--rx-gain-mode manual " \
                            "--rx-gain 50, as tested); give --rx-gain-mode fast_attack for the Pluto's automatic gain"
            else:
                gain_note = "hub: --rx-gain %g given without --rx-gain-mode - using it as a fixed gain (manual)" \
                            % a.rx_gain
        elif a.rx_gain_mode == "manual" and a.rx_gain is None:
            a.rx_gain = 50.0
            gain_note = "hub: --rx-gain-mode manual without --rx-gain - using 50 dB"
    elif a.role == "hub" and a.auto_gain and not a.test and a.rx_gain_mode is None:
        # (v38, 27 Nov) with --auto-gain the hub's flowgraph starts (and restarts at every mode change) at the tested
        # fixed 50 dB instead of the Pluto's fast_attack AGC, until the app has set its gain again; and if automatic
        # gain has to give up, the hub falls back to that fixed gain, not to fast_attack (decoded nothing on 20 Nov)
        a.rx_gain_mode = "manual"
        gain_note = "hub: --auto-gain - the flowgraph starts at a fixed 50 dB until the automatic gain takes over"
    start_console()
    if gain_note:
        print("[run_station] " + gain_note, flush=True)
    a.flowgraph = os.path.abspath(a.flowgraph or find_flowgraph())
    st = Station(a, app_args)
    if gain_note:
        st.gain_note = gain_note
    rc = st.run()
    flush_console()
    sys.exit(rc)


if __name__ == "__main__":
    main()
