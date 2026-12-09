"""triage.py - first look at a test run: reads the diagnostics of every PC and writes one report (v36).

    python triage.py logs\\diag_hub_20261105_141002.zip logs\\diag_nodeA_20261105_141010.zip logs\\diag_nodeB_...zip
    python triage.py logs                      (the newest run of every station in this logs folder)
    python triage.py logs --all                (every run in the folder, oldest first)
    python triage.py <run folder> [...]        (a logs\\<station>_<time>\\ folder instead of a zip)

It writes  triage_report.txt  (next to the first zip / in the logs folder) and prints the same.  It only reads.

What it does (docs/AI_DEBUG_GUIDE.md explains every section of the report and what to do about each finding):
  1. reads every station's files (protocol.log, station.log, flowgraph.log, cpu.log, ping.log, sysinfo.txt, ...);
  2. estimates how far the PCs' clocks differ, from the polls (the hub logs every poll it sends with its sequence
     number, a node logs every poll for it with the same number) and puts every event on the hub's clock;
  3. checks the set-up: the same sdr_link.py build and the same options on every PC, the flowgraph copies;
  4. collects problems: errors, tracebacks, SDR stream errors, flowgraph restarts, SDR ping failures, overload;
  5. summarises the network (nodes online/offline, polls answered, gain, level), the rate (switches, trials, holds),
     failover, the automatic hub choice and the pilot SNR;
  6. follows every chat message / picture / file by its fingerprint ('| msg xxxxxx', v36 9e2200 and later): sent,
     delivered (where, how late), failed with a red line, or lost without a word;
  7. prints one merged timeline of the important events of every station.
Logs of v33-v35 (or older v36 builds) lack the fingerprints, the user lines and the line colours: those sections
then say so and the rest still works.
"""
import ast
import collections
import datetime
import os
import re
import statistics
import sys
import zipfile

TRIAGE_VERSION = "1.1 (2026-11-19, v37)"
BUILDS = {'ff588d': 'v33', '7cfddc': 'v34', 'b76260': 'v35', 'f9671d': 'v36 OLD (before the 2026-11-03 fixes)',
          '9e2200': 'v36 OLD (before the take-back key fix and the log fingerprints)',
          'bb4243': 'v36 OLD (2026-11-17 morning)', '636adc': 'v36 OLD (2026-11-17)', '796c25': 'v36 OLD (2026-11-17)',
          '48b903': 'v36', 'dbe37d': 'v37', '3dd049': 'v37 (2026-11-20 evening: resend fix)',
          'b2cca8': 'v38 (first build, 47-byte payload)',
          '56c504': 'v38 (26 Nov, before --band)', '06384c': 'v38 (26 Nov, before packing)', '6d8220': 'v38 (26 Nov, careful rate policy)', '875dcc': 'v38 (26 Nov, before stop after 2 fails)', 'eb6f29': 'v38 (26 Nov, before one gain for all)', '23cb92': 'v38 (27 Nov, before user names)', '0d77e5': 'v38', '8d27de': 'v38', '80355f': 'v38 (27 Nov, before the failover fix)', 'dd4ae4': 'v38', '9a90fe': 'v38', '6ddfb4': 'v38', 'cefc45': 'v39'}
OLD_BUILDS = ('f9671d', '9e2200', 'bb4243', '636adc', '796c25')
RUN_DIR = re.compile(r"^(hub|node[A-D])(_test[A-D]?)?_(\d{8}_\d{6})$")
DIAG_ZIP = re.compile(r"^diag_(hub|node[A-D])(_test[A-D]?)?_(\d{8}_\d{6})\.zip$")
LINE_T = re.compile(r"^(\d\d):(\d\d):(\d\d)(?:\.(\d{1,6}))?\s(.*)$")
GUIDE = "AI_DEBUG_GUIDE.md"


# ============================================================================================ reading the runs
class Run:
    """one station's run: its files as lines, and the times of its log lines in seconds of its own clock"""

    def __init__(self, label, files, folder_name):
        self.label = label                    # where it came from
        self.files = files                    # name -> list of lines
        m = RUN_DIR.match(folder_name or "")
        self.stamp = m.group(3) if m else None
        self.test = bool(m and m.group(2))
        who = m.group(1) if m else None
        self.station = 'E' if who == 'hub' else (who[-1] if who else None)
        self.start = self._start_line()
        if self.station is None:
            self.station = self._station_from_start()
        self.offset = 0.0                     # add to this station's times to get the hub's clock
        self.offset_note = "reference" if self.station == 'E' else "not estimated"
        self.day0 = None
        self._base = None

    def lines(self, name):
        return self.files.get(name, [])

    def _start_line(self):
        for l in self.lines("protocol.log")[:400]:
            if " START build " in l:
                return l
        return None

    def _station_from_start(self):
        if not self.start:
            return None
        if "hub.py" in self.start:
            return 'E'
        m = re.search(r"--node ([A-D])|'node': '([A-D])'", self.start)
        return (m.group(1) or m.group(2)) if m else None

    @property
    def build(self):
        m = re.search(r"START build (\w+)", self.start or "")
        return m.group(1) if m else None

    @property
    def args(self):
        m = re.search(r"\| args (\{.*\})\s*$", self.start or "")
        if not m:
            return {}
        try:
            return ast.literal_eval(m.group(1))
        except Exception:
            return {}

    @property
    def name(self):
        return "hub E" if self.station == 'E' else "node %s" % self.station


def _read_zip(path):
    files = {}
    with zipfile.ZipFile(path) as z:
        for n in z.namelist():
            if n.endswith('/'):
                continue
            base = n.replace("\\", "/")
            if base.startswith("flowgraph_copies/") or base.startswith("failover_state/"):
                key = base
            else:
                key = base.split("/")[-1]
            try:
                files[key] = z.read(n).decode("utf-8", errors="replace").splitlines()
            except Exception:
                files[key] = []
    return files


def _read_dir(path):
    files = {}
    for root, _dirs, fs in os.walk(path):
        for f in fs:
            full = os.path.join(root, f)
            rel = os.path.relpath(full, path).replace("\\", "/")
            if f.endswith((".zip", ".png", ".pem")):
                continue
            try:
                with open(full, encoding="utf-8", errors="replace") as fh:
                    files[rel if "/" in rel else f] = fh.read().splitlines()
            except OSError:
                files[f] = []
    return files


def collect(paths, every=False):
    """-> [Run]"""
    runs, notes = [], []
    for p in paths:
        p = os.path.abspath(p)
        if os.path.isfile(p) and p.lower().endswith(".zip"):
            m = DIAG_ZIP.match(os.path.basename(p))
            name = "%s%s_%s" % (m.group(1), m.group(2) or "", m.group(3)) if m else ""
            runs.append(Run(p, _read_zip(p), name))
        elif os.path.isfile(os.path.join(p, "protocol.log")) or os.path.isfile(os.path.join(p, "station.log")):
            runs.append(Run(p, _read_dir(p), os.path.basename(p)))
        elif os.path.isdir(p):
            found = {}
            for n in sorted(os.listdir(p)):
                full = os.path.join(p, n)
                m = RUN_DIR.match(n) if os.path.isdir(full) else DIAG_ZIP.match(n)
                if not m or m.group(2):
                    continue                              # link tests (--test) are not network runs
                found.setdefault((m.group(1), m.group(3)), []).append(full)
            if not found:
                notes.append("%s: no station runs or diag zips in this folder" % p)
            per = {}
            for (who, stamp), items in sorted(found.items(), key=lambda kv: kv[0][1]):
                full = [x for x in items if os.path.isdir(x)] or items     # the folder when both exist
                per.setdefault(who, []).append(full[0])
            for who, items in sorted(per.items()):
                for full in (items if every else items[-1:]):
                    if full.endswith(".zip"):
                        m = DIAG_ZIP.match(os.path.basename(full))
                        runs.append(Run(full, _read_zip(full), "%s_%s" % (m.group(1), m.group(3))))
                    else:
                        runs.append(Run(full, _read_dir(full), os.path.basename(full)))
            if not every and any(len(v) > 1 for v in per.values()):
                notes.append("%s holds several runs per station: the newest of each is used (--all for every run)"
                             % p)
        else:
            notes.append("%s: not found" % p)
    return runs, notes


# ============================================================================================ time
def parse_t(line):
    """'14:05:03.123 ...' -> (seconds of the day, rest) or (None, line)"""
    m = LINE_T.match(line)
    if not m:
        return None, line
    frac = float("0." + m.group(4)) if m.group(4) else 0.0
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + frac, m.group(5)


class Clock:
    """per station and file: seconds of the day -> seconds since the station's first line, across midnight"""

    def __init__(self):
        self.last = {}
        self.add = {}

    def t(self, key, sod):
        last = self.last.get(key)
        add = self.add.get(key, 0.0)
        if last is not None and sod + add < last - 6 * 3600:
            add += 86400.0                                  # after midnight
            self.add[key] = add
        v = sod + add
        self.last[key] = v
        return v


def events_of(run, name, clock=None):
    """[(t own clock, level, message)] of one file"""
    clock = clock or Clock()
    out = []
    for l in run.lines(name):
        sod, rest = parse_t(l)
        if sod is None:
            if out:                                    # a continuation line (traceback): keep it with the last one
                out[-1] = (out[-1][0], out[-1][1], out[-1][2] + "\n" + l)
            continue
        t = clock.t((run.label, name), sod)
        lvl = ""
        m = re.match(r"(DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+(.*)$", rest)
        if m and name == "protocol.log":
            lvl, rest = m.group(1), m.group(2)
        out.append((t, lvl, rest))
    return out


def estimate_offsets(runs, ev):
    """clock offsets from the polls: 'POLL -> A seq N' at the station that runs the hub, 'POLL for us seq N' at A.
    The poll is logged by the hub when it is handed to the flowgraph and by the node when it is decoded; the
    difference contains the transmit latency (tens of ms), so offsets are good to about 0.1 s."""
    sent = collections.defaultdict(list)            # (target station, seq) -> [(t, sender run index)]
    for i, r in enumerate(runs):
        for t, _lvl, msg in ev[i]["protocol.log"]:
            if msg.startswith("POLL -> "):
                m = re.match(r"POLL -> (\S+) seq (\d+)", msg)
                if m:
                    sent[(m.group(1)[0], int(m.group(2)))].append((t, i))
    pair = collections.defaultdict(list)            # (i sender, j receiver) -> [t_j - t_i]
    for j, r in enumerate(runs):
        if r.station is None:
            continue
        for t, _lvl, msg in ev[j]["protocol.log"]:
            if msg.startswith("POLL for us seq"):
                m = re.match(r"POLL for us seq (\d+)", msg)
                if not m:
                    continue
                cands = sent.get((r.station, int(m.group(1))), [])
                if cands:
                    best = min(cands, key=lambda c: abs(t - c[0]))
                    if abs(t - best[0]) < 3600:
                        pair[(best[1], j)].append(t - best[0])
    rel = {}
    for (i, j), ds in pair.items():
        if len(ds) >= 5:
            med = statistics.median(ds)
            spread = statistics.median([abs(d - med) for d in ds])
            rel[(i, j)] = (med, spread, len(ds))
    ref = next((k for k, r in enumerate(runs) if r.station == 'E'), 0)
    known = {ref: 0.0}
    runs[ref].offset_note = "reference clock (%s)" % runs[ref].name
    changed = True
    while changed:
        changed = False
        for (i, j), (med, spread, n) in rel.items():
            if i in known and j not in known:
                known[j] = known[i] - med               # t_hub = t_j - med (when i is the reference)
                runs[j].offset_note = "%+.2f s (from %d polls, spread %.2f s)" % (known[j], n, spread)
                changed = True
            elif j in known and i not in known:
                known[i] = known[j] + med
                runs[i].offset_note = "%+.2f s (from %d polls, spread %.2f s)" % (known[i], n, spread)
                changed = True
    for k, r in enumerate(runs):
        if k in known:
            r.offset = known[k]
        elif r.offset_note == "not estimated":
            r.offset_note = ("not estimated (no matching POLL lines: protocol.log without DEBUG lines, or no common "
                             "time) - times of this station are its own clock")
    return rel


# ============================================================================================ the report
class Report:
    def __init__(self):
        self.findings = []            # (severity 0 bad / 1 warn / 2 note, text, guide section)
        self.sections = []            # (title, [lines])
        self.timeline = []            # (t hub clock, station, text)

    def find(self, sev, text, ref=None):
        self.findings.append((sev, text, ref))

    def section(self, title, lines):
        self.sections.append((title, lines))

    def tl(self, t, who, text):
        self.timeline.append((t, who, text))


def hms(t):
    if t is None:
        return "--:--:--"
    t = round(t, 1) % 86400.0
    return "%02d:%02d:%04.1f" % (t // 3600, (t // 60) % 60, t % 60)


def clean(msg):
    """a window line without its colour mark: 'MSG [Rate] ... {blue}' -> '[Rate] ...'"""
    msg = re.sub(r" \{[a-z]+\}$", "", msg)
    return msg[4:] if msg.startswith("MSG ") else msg


def short(s, n=200):
    s = s.replace("\n", " | ")
    return s if len(s) <= n else s[:n - 3] + "..."


def analyse(runs, notes):
    R = Report()
    for n in notes:
        R.find(2, n)
    ev = []
    for r in runs:
        d = {}
        for name in ("protocol.log", "station.log", "flowgraph.log", "app_console.log", "cpu.log", "ping.log"):
            d[name] = events_of(r, name)
        ev.append(d)
    if not runs:
        R.find(0, "no runs found - give the diag zips of every PC (logs\\diag_<station>_<time>.zip)", "2")
        return R
    estimate_offsets(runs, ev)

    def H(i, t):
        return t + runs[i].offset                    # this station's time on the hub's clock

    # ---------------------------------------------------------------- 1. what was read
    lines = []
    for i, r in enumerate(runs):
        b = r.build
        ver = BUILDS.get(b, "a build not in this triage's list" if b else "?")
        lines.append("%-7s %s" % (r.name, r.label))
        lines.append("        build %s (%s), run %s, %d protocol.log lines, files: %s" % (
            b or "?", ver, r.stamp or "?", len(r.lines("protocol.log")),
            ", ".join(sorted(k for k in r.files if "/" not in k))))
        lines.append("        clock: %s" % r.offset_note)
        si = [l for l in r.lines("sysinfo.txt") if l.startswith(("clock", "command", "python exe", "settings",
                                                                  "speed", "adaptive rate", "version"))]
        lines += ["        " + short(l, 230) for l in si[:12]]
        if not r.start:
            R.find(0, "%s: no START line in protocol.log - the app did not start, or protocol.log is missing "
                      "(look at station.log and app_console.log)" % r.name, "4.1")
        if b in OLD_BUILDS:
            R.find(0, "%s runs an earlier build (%s, %s): copy the newest folder (v38_ether) again to every PC" % (
                r.name, b, BUILDS[b]), "4.1")
    # where each station's log starts and ends (hub clock): a log that ends early = that app was closed or crashed
    spans = {}
    for i, r in enumerate(runs):
        P = ev[i]["protocol.log"]
        if P:
            spans[r.name] = (H(i, P[0][0]), H(i, P[-1][0]))
            lines.append("        protocol.log from %s to %s (hub clock)" % (hms(spans[r.name][0]), hms(spans[r.name][1])))
    if len(spans) > 1:
        last = max(e for _s, e in spans.values())
        for name, (_s, e) in spans.items():
            if last - e > 60:
                R.find(2, "%s's log ends at %s, %.0f s before the others: its app was closed, crashed or its PC "
                          "stopped (section 3 of this report; protocol_crash.txt)" % (name, hms(e), last - e), "5.9")
    R.section("1. What was read", lines)
    stations = collections.Counter(r.station for r in runs)
    for s, n in stations.items():
        if n > 1:
            R.find(1, "%d runs of station %s were given: their events are mixed in this report - give one run per "
                      "station" % (n, s))
    if 'E' not in stations:
        R.find(1, "no run of hub E: the network view (polls answered, gain, rate decisions) is missing", "2")

    # ---------------------------------------------------------------- 2. set-up consistency
    lines = []
    builds = {r.name: r.build for r in runs if r.build}
    if len(set(builds.values())) > 1:
        R.find(0, "different sdr_link.py builds: %s - every PC must run the same folder" %
               ", ".join("%s %s" % kv for kv in builds.items()), "4.1")
    keys = ('samp_rate', 'bps', 'adaptive_rate', 'rates', 'failover', 'auto_hub', 'pilot', 'pilot_no_gate', 'sps',
            'usrp_rate')
    table = {}
    for r in runs:
        a = r.args
        if a:
            table[r.name] = {k: a.get(k) for k in keys}
            lines.append("%-7s %s" % (r.name, ", ".join("%s=%s" % (k, a.get(k)) for k in keys if k in a)))
            if r.station == 'E':
                lines.append("        auto_gain=%s" % a.get('auto_gain'))
    for k in keys:
        vals = {n: v[k] for n, v in table.items()}
        if k == 'samp_rate' and any(v.get('adaptive_rate') for v in table.values()):
            continue                                   # the start rate may differ when adaptive (it follows the hub)
        if len(set(map(str, vals.values()))) > 1:
            R.find(0, "option %s differs between the PCs: %s - use the same options on every PC" % (
                k, ", ".join("%s %s" % kv for kv in vals.items())), "4.2")
    for i, r in enumerate(runs):
        for t, _l, msg in ev[i]["station.log"]:
            if "contains:" in msg and "flowgraph copy" in msg:
                lines.append("%-7s %s" % (r.name, short(msg, 220)))
            if msg.startswith("ERROR:") or " ERROR: " in msg[:40]:
                R.find(0, "%s station.log %s: %s" % (r.name, hms(H(i, t)), short(msg)), "5.3")
                R.tl(H(i, t), r.station, "ERROR " + short(msg, 160))
            if msg.startswith("starting app:"):
                lines.append("%-7s app: %s" % (r.name, short(msg[14:], 300)))
    R.section("2. Set-up (options of every PC, flowgraph copies)", lines)

    # ---------------------------------------------------------------- 3. problems of the PCs, SDRs, programs
    lines = []
    for i, r in enumerate(runs):
        P = ev[i]["protocol.log"]
        S = ev[i]["station.log"]
        F = ev[i]["flowgraph.log"]
        cnt = collections.Counter()
        first = {}

        def note(key, t, text):
            cnt[key] += 1
            if key not in first:
                first[key] = (t, text)
        for t, lvl, msg in P:
            if lvl in ("ERROR", "CRITICAL") or "Traceback" in msg:
                note("protocol.log errors / tracebacks", t, msg)
                if cnt["protocol.log errors / tracebacks"] <= 5:
                    R.tl(H(i, t), r.station, "APP ERROR " + short(msg, 160))
            if msg.startswith("MSG [Internal]"):
                note("[Internal] window lines (software errors)", t, msg)
            if msg.startswith("FLOWGRAPH-STALLED") or "WATCHDOG" in msg[:12]:
                note("flowgraph stalled / watchdog", t, msg)
            if "not accepting data" in msg:
                note("'Flowgraph is not accepting data' (the app could not send to the flowgraph)", t, msg)
            if "answered polls too slowly" in msg or "late_poll" in msg:
                note("this PC answered polls too slowly", t, msg)
        for t, _l, msg in S:
            if "FLOWGRAPH EXITED" in msg:
                note("flowgraph exits", t, msg)
                R.tl(H(i, t), r.station, short(msg, 160))
            if "restarting flowgraph" in msg:
                note("flowgraph restarts", t, msg)
            if "NOT RESPONDING to ping" in msg:
                note("SDR not answering ping (episodes)", t, msg)
                R.tl(H(i, t), r.station, short(msg, 160))
            if "the SDR stream stopped" in msg:
                note("SDR stream stopped (flowgraph ended by the launcher)", t, msg)
            if "INTERNAL" in msg:
                note("launcher internal errors", t, msg)
            if "failed" in msg and "times in a row" in msg:
                note("flowgraph keeps failing at the start", t, msg)
            if "could not open its network port" in msg:
                note("flowgraph port busy (Address in use)", t, msg)
            if "receive chain froze" in msg:
                note("receive chain froze", t, msg)
        ou = 0
        for t, _l, msg in F:
            if re.search(r"Unable to refill|Unable to push|10054|10053|10060", msg):
                note("SDR stream errors (IIO: Unable to refill/push buffer, 10053/10054/10060)", t, msg)
                if cnt["SDR stream errors (IIO: Unable to refill/push buffer, 10053/10054/10060)"] <= 3:
                    R.tl(H(i, t), r.station, "IIO " + short(msg, 140))
            if "Traceback" in msg:
                note("flowgraph tracebacks", t, msg)
            if re.fullmatch(r"[OUaULSs]+", msg.strip() or "-"):
                ou += msg.count("O") + msg.count("U")
            if "WARNING" in msg and "[run_station]" in msg:
                note("flowgraph additions not available (WARNING from run_station's code)", t, msg)
        for t, _l, msg in ev[i]["app_console.log"]:
            if "Traceback" in msg or "Error" in msg[:40]:
                note("app console errors / tracebacks", t, msg)
        cpu = []
        for t, _l, msg in ev[i]["cpu.log"]:
            for name, v in re.findall(r"(flowgraph|app) (\d+)%", msg):
                cpu.append((name, int(v)))
        if any(c is not None for c in r.lines("protocol_crash.txt")[1:]) and \
                any(l.strip() for l in r.lines("protocol_crash.txt")[1:]):
            note("crash / hang dump in protocol_crash.txt", 0.0, "\n".join(r.lines("protocol_crash.txt")[:8]))
        if ou:
            cnt["O/U letters in flowgraph.log (sample overflow / underflow)"] = ou
        if not cnt and not cpu:
            lines.append("%-7s nothing found" % r.name)
            continue
        for k, n in sorted(cnt.items()):
            t, text = first.get(k, (None, ""))
            lines.append("%-7s %-70s %5d   first %s: %s" % (r.name, k, n, hms(H(i, t)) if t else "-", short(text, 150)))
        for name in ("flowgraph", "app"):
            v = [c for nm, c in cpu if nm == name]
            if v:
                lines.append("%-7s CPU %-9s median %3d%%  max %3d%% of one core (%d samples)" % (
                    r.name, name, statistics.median(v), max(v), len(v)))
                if max(v) > 90:
                    R.find(1, "%s: %s CPU reached %d%% of one core - this PC may be too slow at that moment "
                              "(close other programs; lower rate)" % (r.name, name, max(v)), "5.3")
        for k, n in cnt.items():
            if k.startswith(("protocol.log errors", "[Internal]", "flowgraph tracebacks", "app console",
                             "crash / hang", "launcher internal")):
                R.find(0, "%s: %d x %s (first: %s)" % (r.name, n, k, short(first[k][1], 160)), "5.9")
            elif k.startswith(("SDR stream errors", "flowgraph exits", "SDR not answering", "flowgraph keeps",
                               "flowgraph port busy", "receive chain froze", "flowgraph stalled")):
                R.find(1, "%s: %d x %s" % (r.name, n, k), "5.3")
            elif k.startswith(("this PC answered polls too slowly", "O/U letters")) and n > 20:
                R.find(1, "%s: %d x %s" % (r.name, n, k), "5.3")
            elif k.startswith("'Flowgraph is not accepting data'") and n > 1:
                R.find(1, "%s: %d x %s" % (r.name, n, k), "5.3")
    R.section("3. Problems of the PCs, SDRs and programs", lines)

    # ---------------------------------------------------------------- 4. network: online, polls, gain, levels
    lines = []
    for i, r in enumerate(runs):
        P = ev[i]["protocol.log"]
        online = collections.defaultdict(list)
        for t, _l, msg in P:
            m = re.match(r"MSG \[Network\] Node (\S+(?: \(Hub\))?) is (online|offline)", msg)
            if m:
                online[m.group(1)].append((t, m.group(2)))
                if m.group(2) == 'offline':
                    R.tl(H(i, t), r.station, "%s sees %s go OFFLINE" % (r.name, m.group(1)))
            for pat, txt in (("MSG [Security] Hub Connection Authenticated", "authenticated with the hub"),
                             ("MSG [Network] Hub restarted", "the hub restarted / changed - re-authenticating")):
                if msg.startswith(pat):
                    R.tl(H(i, t), r.station, txt)
            if re.match(r"MSG \[Security\] Node \S+ Authenticated", msg):
                R.tl(H(i, t), r.station, short(clean(msg), 120))
            if msg.startswith("MSG [Network] This node hears the hub, but the hub does not hear"):
                R.find(1, "%s %s: it hears the hub but the hub does not hear it (uplink: this node's TX / the hub's "
                          "RX, antennas, distance)" % (r.name, hms(H(i, t))), "5.1")
            if "Hub not heard" in msg and msg.startswith("MSG"):
                online['(hub)'].append((t, 'not heard'))
        for who, evs in sorted(online.items()):
            offs = [e for e in evs if e[1] != 'online']
            lines.append("%-7s %-8s %d x online, %d x offline/not heard%s" % (
                r.name, who, sum(1 for e in evs if e[1] == 'online'), len(offs),
                (" (first offline %s)" % hms(H(i, offs[0][0]))) if offs else ""))
            if len(offs) >= 3:
                R.find(1, "%s saw %s go offline / not heard %d times - weak or unequal links, or a PC/SDR problem "
                          "(compare with section 3 for that station)" % (r.name, who, len(offs)), "5.2")
        # HEALTH: per node of the hub, or the node's view of the hub
        per = collections.defaultdict(lambda: collections.defaultdict(list))
        for t, _l, msg in P:
            if not msg.startswith("HEALTH "):
                continue
            # (v37) gain= is there only with --auto-gain: optional (before, runs without it had no per-node lines here)
            for m in re.finditer(r"\b([A-D]):(ON|off) polls=(\d+) replies=(\d+) missed=(\d+) late=(\d+) frames=(\d+)"
                                 r"[^|]*?heard=(\S+?)(?: ago)?(?: gain=(\S+))?(?: level=(-?[\d.]+)dBFS)?(?=\s|$)", msg):
                d = per[m.group(1)]
                d['polls'].append(int(m.group(3)))
                d['replies'].append(int(m.group(4)))
                d['missed'].append(int(m.group(5)))
                d['late'].append(int(m.group(6)))
                d['frames'].append(int(m.group(7)))
                if m.group(9) and m.group(9).isdigit():
                    d['gain'].append(int(m.group(9)))
                if m.group(10):
                    d['level'].append(float(m.group(10)))
                d['on'].append(m.group(2) == 'ON')
            m = re.search(r"hub heard ([\d.]+)s ago, auth=(\w+), polls-for-us=(\d+) replies=(\d+) late-polls=(\d+)",
                          msg)
            if m:
                d = per['hub']
                d['polls'].append(int(m.group(3)))
                d['replies'].append(int(m.group(4)))
                d['late'].append(int(m.group(5)))
                d['heard_ago'].append(float(m.group(1)))
            m = re.search(r"level med (-?[\d.]+) p90 (-?[\d.]+) max (-?[\d.]+) dBFS", msg)
            if m:
                per['_rx']['med'].append(float(m.group(1)))
                per['_rx']['max'].append(float(m.group(3)))
                # (v37) without --auto-gain: a node's level at the hub = p90 of a window in which it sent >= 80 % of
                # the frames for >= 1.5 s; clipping = max >= -1 dBFS in a window with frames, not while switching
                fr = {n: int(f) for n, f in re.findall(r"\b([A-D]):(?:ON|off) [^|]*?frames=(\d+)", msg)}
                md = re.match(r"HEALTH (\d+) kS/s( QPSK)?", msg)
                tot = sum(fr.values())
                if r.station == 'E' and md and tot:
                    n, f = max(fr.items(), key=lambda kv: kv[1])
                    sr, bps = int(md.group(1)) * 1000, 2 if md.group(2) else 1
                    if f >= 0.8 * tot and f * 576.0 / (sr / 4.0 * bps) >= 1.5:
                        per['_lvl'][n].append(float(m.group(2)))
                    if float(m.group(3)) >= -1.0 and 'SWITCHING' not in msg[:60]:
                        per['_clip']['n'].append(t)
        lv = per.pop('_lvl', {})
        clips = per.pop('_clip', {}).get('n', [])
        if lv or clips:
            strong = sorted(((n, statistics.median(v)) for n, v in lv.items()), key=lambda x: -x[1])
            lines.append("%-7s level of each node at the hub (estimated from HEALTH; fine -25 ... -8 dBFS): %s; %d "
                         "window(s) with clipping" % (r.name, ", ".join("%s %d dBFS (%d windows)" % (
                             n, int(round(v)), len(lv[n])) for n, v in strong) or "-", len(clips)))
            hot = [(n, v) for n, v in strong if v >= -6.0]
            if hot and clips:
                R.find(1, "%s: Node %s arrives at the hub at about %d dBFS and the hub's receiver clipped in %d "
                          "HEALTH windows - too close / too strong: its replies get lost (move it, turn its antenna, "
                          "or a lower --rx-gain on the hub)" % (r.name, hot[0][0], int(round(hot[0][1])), len(clips)), "5.2")
        for who, d in sorted(per.items()):
            if who == '_rx':
                if d['max']:
                    mx = max(d['max'])
                    lines.append("%-7s receive level: median of medians %.1f dBFS, highest %.1f dBFS" % (
                        r.name, statistics.median(d['med']), mx))
                    if mx > -1.0:
                        R.find(1, "%s: receive level reached %.1f dBFS - the receiver clips (too strong: more "
                                  "distance, --tx-atten on the sender, or less RX gain)" % (r.name, mx), "5.2")
                continue
            if who == 'hub':
                p, rp = sum(d['polls']), sum(d['replies'])
                lines.append("%-7s polls for this node %d, answered %d; late polls %d; hub last heard up to %.0f s "
                             "ago" % (r.name, p, rp, sum(d['late']), max(d['heard_ago'] or [0])))
                if sum(d['late']) > 5:
                    R.find(1, "%s: %d polls arrived too late to answer (this PC or its SDR link is slow: CPU, "
                              "other programs, Ethernet)" % (r.name, sum(d['late'])), "5.2")
                continue
            if not any(d['on']):
                continue
            p, rp = sum(d['polls']), sum(d['replies'])
            pct = 100.0 * rp / p if p else 0.0
            g = d['gain']
            lv = d['level']
            lines.append("%-7s node %s: polls %d, replies %d (%.0f%%), missed %d, late %d, frames %d; RX gain %s; "
                         "level %s" % (r.name, who, p, rp, pct, sum(d['missed']), sum(d['late']), sum(d['frames']),
                                       ("%d..%d dB" % (min(g), max(g))) if g else "-",
                                       ("median %.1f dBFS" % statistics.median(lv)) if lv else "-"))
            if p >= 20 and pct < 90:
                R.find(1, "hub: node %s answered only %.0f%% of %d polls - its link is weak (uplink or downlink: "
                          "compare with node %s's own 'polls for this node' line)" % (who, pct, p, who), "5.2")
            if lv and statistics.median(lv) < -35:
                R.find(1, "hub: node %s arrives weakly (median %.1f dBFS)%s" % (
                    who, statistics.median(lv), " with the RX gain at %d dB" % max(g) if g else ""), "5.2")
            if g and max(g) >= 70:
                R.find(1, "hub: RX gain for node %s reached its maximum (%d dB): that node is far / weak" % (
                    who, max(g)), "5.2")
    R.section("4. Network: online / offline, polls answered, gain, levels", lines)

    # ---------------------------------------------------------------- 5. rate
    lines = []
    for i, r in enumerate(runs):
        P = ev[i]["protocol.log"]
        for t, _l, msg in P:
            if msg.startswith(("RATE-TRIAL", "RATE-CANCEL", "RATE-ANNOUNCE ", "RATE-SCAN", "RATE-MANUAL",
                               "RATE-MEMORY", "USER rate choice", "RATE-STOP")) or \
                    msg.startswith("MSG [Rate] Now running") or "did not hold up" in msg[:80]:
                if r.station == 'E' or msg.startswith(("RATE-SCAN", "RATE-MEMORY", "MSG [Rate] Now running")):
                    lines.append("%s %-7s %s" % (hms(H(i, t)), r.name, short(msg, 230)))
            if msg.startswith(("RATE-MANUAL", "USER rate choice", "RATE-SCAN: found the hub", "RATE-STOP")):
                R.tl(H(i, t), r.station, short(msg, 160))
            if msg.startswith("MSG [Rate] Now running"):
                R.tl(H(i, t), r.station, short(clean(msg), 140))
            if r.station == 'E' and msg.startswith("RATE-SWITCH ") and " -> " in msg:
                R.tl(H(i, t), r.station, short(msg, 140))
            if msg.startswith("RATE-TRIAL") and ("FAILED" in msg or "passed" in msg):
                R.tl(H(i, t), r.station, short(msg, 160))
            if msg.startswith("RATE-CANCEL"):
                R.tl(H(i, t), r.station, short(msg, 160))
        holds = collections.OrderedDict()
        for t, _l, msg in P:
            if msg.startswith("RATE-HOLD "):
                key = re.sub(r"[-\d.]+", "#", msg)[:160]
                if key not in holds:
                    holds[key] = [t, msg, 0]
                holds[key][2] += 1
        for key, (t, msg, n) in list(holds.items())[:12]:
            lines.append("%s %-7s %dx %s" % (hms(H(i, t)), r.name, n, short(msg, 230)))
        for t, _l, msg in ev[i]["station.log"]:
            m = re.search(r"RATE-SWITCH: flowgraph for (.+?) started \(([\d.]+) s after the request", msg)
            if m and float(m.group(2)) > 3.0:
                R.find(1, "%s: the flowgraph took %s s to restart for %s (normally < 1 s)" % (
                    r.name, m.group(2), m.group(1)), "5.4")
        fails = [msg for _t, _l, msg in P if msg.startswith("RATE-TRIAL") and "FAILED" in msg]
        if len(fails) >= 3:
            R.find(2, "%s: %d failed rate trials - normal when a link is marginal; the reasons are in section 5" % (
                r.name, len(fails)), "5.4")
        canc = [msg for _t, _l, msg in P if msg.startswith("RATE-CANCEL")]
        if canc:
            R.find(1, "%s: %d rate switches cancelled because a node did not confirm (its downlink is weak): %s" % (
                r.name, len(canc), short(canc[0], 120)), "5.4")
    # (v37) how long each node run took to get in (START -> authenticated with the hub)
    for i, r in enumerate(runs):
        if r.station == 'E':
            continue
        P = ev[i]["protocol.log"]
        t0 = next((t for t, _l, msg in P if msg.startswith("START build")), None)
        t1 = next((t for t, _l, msg in P if msg.startswith("MSG [Security] Hub Connection Authenticated")), None)
        if t0 is None:
            continue
        if t1 is None:
            end = P[-1][0] if P else t0
            lines.append("%s %-7s never authenticated with the hub (run of %.0f s)" % (hms(H(i, t0)), r.name, end - t0))
            if end - t0 > 90:
                R.find(1, "%s never got in during its %.0f s run: see its RATE-SCAN lines (section 5) and "
                          "AI_DEBUG_GUIDE.md 5.10" % (r.name, end - t0), "5.10")
        else:
            lines.append("%s %-7s in (authenticated with the hub) %.0f s after it started" % (
                hms(H(i, t0)), r.name, t1 - t0))
            if t1 - t0 > 60:
                R.find(2, "%s took %.0f s to get in (v37 aims at < 45 s): see its RATE-SCAN lines (section 5) and "
                          "AI_DEBUG_GUIDE.md 5.10" % (r.name, t1 - t0), "5.10")
    R.section("5. Rate: switches, trials, modes chosen by hand, holds (hub), searches and join times (nodes)",
              lines or ["no adaptive-rate events"])

    # ---------------------------------------------------------------- 6. failover and auto hub
    lines = []
    for i, r in enumerate(runs):
        P = ev[i]["protocol.log"]
        for t, _l, msg in P:
            if msg.startswith("FAILOVER ") and any(k in msg for k in (
                    "TAKEOVER", "HAND-OVER", "ROLE-SWITCH", "hub change", "role move", "becomes the hub",
                    "Stepping back", "step down", "could not", "kept", "go along", "go out", "not delivered",
                    "did not join", "asks for the hub role", "starts as the hub", "listens")):
                lines.append("%s %-7s %s" % (hms(H(i, t)), r.name, short(msg, 230)))
                if any(k in msg for k in ("TAKEOVER", "HAND-OVER", "ROLE-SWITCH", "hub change", "role move to")):
                    R.tl(H(i, t), r.station, short(msg, 170))
                if "TAKEOVER:" in msg or "HAND-OVER:" in msg:
                    R.find(2, "%s %s: %s" % (r.name, hms(H(i, t)), short(msg, 160)), "5.6")
            if msg.startswith("AUTOHUB ") and any(k in msg for k in ("round", "decision", "links", "No automatic")):
                lines.append("%s %-7s %s" % (hms(H(i, t)), r.name, short(msg, 300)))
                if "decision" in msg or msg.startswith("AUTOHUB round") and "finished" in msg:
                    R.tl(H(i, t), r.station, short(msg, 170))
            if msg.startswith("SNIFF turn over") or msg.startswith("SNIFF turn cut short"):
                lines.append("%s %-7s %s" % (hms(H(i, t)), r.name, short(msg, 230)))
            if msg.startswith("MSG [Security] Not connecting"):
                R.find(0, "%s %s: %s" % (r.name, hms(H(i, t)), short(clean(msg), 200)), "5.6")
            if "cannot change rx_freq" in msg or "cannot change tx_freq" in msg:
                R.find(0, "%s: a listening turn could not retune the flowgraph (%s)" % (r.name, short(msg, 120)), "5.7")
            if msg.startswith("MSG [Auto hub] No automatic hub choice"):
                R.find(1, "%s: %s" % (r.name, short(clean(msg), 200)), "5.7")
            if "could not be delivered (hub E is gone)" in msg:
                R.find(1, "%s %s: messages for E dropped (correct only after a hub crash; at a planned move it is a "
                          "v36 bug): %s" % (r.name, hms(H(i, t)), short(clean(msg), 120)), "5.6")
        for k in sorted(r.files):
            if k.startswith("failover_state/") and k.endswith(".json"):
                lines.append("%-7s %s at the end: %s" % (r.name, k, short(" ".join(r.files[k]), 220)))
        for t, _l, msg in ev[i]["station.log"]:
            m = re.search(r"ROLE-SWITCH: flowgraph started as (\w+) \(([\d.]+) s after the request", msg)
            if m:
                lines.append("%s %-7s launcher: flowgraph restarted as %s in %s s" % (hms(H(i, t)), r.name,
                                                                                      m.group(1), m.group(2)))
    R.section("6. Failover (v34) and automatic hub choice (v35)", lines or ["no failover / auto-hub events"])

    # ---------------------------------------------------------------- 7. pilot SNR
    lines = []
    for i, r in enumerate(runs):
        P = ev[i]["protocol.log"]
        last = {}
        for t, _l, msg in P:
            m = re.match(r"PILOT (Node \S+|hub \S+|\S+ \(Hub\)|the hub) at (.+?): (.*)$", msg)
            if m:
                last[(m.group(1), m.group(2))] = (t, m.group(3))
            if msg.startswith("PILOT no records"):
                R.find(1, "%s: %s" % (r.name, short(msg, 200)), "5.8")
        for (who, mode), (t, rest) in sorted(last.items(), key=lambda kv: kv[1][0]):
            lines.append("%-7s %s at %s (last %s): %s" % (r.name, who, mode, hms(H(i, t)), short(rest, 200)))
        for t, _l, msg in ev[i]["flowgraph.log"]:
            if "pilot estimator" in msg and ("self-test" in msg or "not available" in msg or "WARNING" in msg):
                lines.append("%-7s flowgraph: %s" % (r.name, short(msg, 220)))
                if "not available" in msg or "FAILED" in msg:
                    R.find(1, "%s: the pilot estimator is not running: %s" % (r.name, short(msg, 160)), "5.8")
    R.section("7. Pilot SNR (v36 --pilot): the last reading of every link and mode", lines or ["no PILOT lines"])

    # ---------------------------------------------------------------- 8. messages, end to end
    lines = []
    sends, delivers = [], collections.defaultdict(list)
    have_ids = False
    for i, r in enumerate(runs):
        for t, _l, msg in ev[i]["protocol.log"]:
            m = re.match(r"USER send (\w+)( URGENT)? to (.+?): (\d+) bytes(?: '(.*)')? \| msg (\w{6})", msg)
            if m:
                have_ids = True
                sends.append(dict(t=H(i, t), frm=r.station, kind=m.group(1), to=m.group(3), n=int(m.group(4)),
                                  label=m.group(5), id=m.group(6)))
                continue
            m = re.match(r"DELIVER (\w+)( URGENT)? from (\S+(?: \(Hub\))?)( \(broadcast\))?: (\d+) bytes \| msg (\w{6})",
                         msg)
            if m:
                delivers[m.group(6)].append(dict(t=H(i, t), at=r.station, frm=m.group(3)))
    reds = collections.defaultdict(list)
    for i, r in enumerate(runs):
        for t, _l, msg in ev[i]["protocol.log"]:
            if msg.startswith("MSG ") and (msg.endswith("{red}") or "✗" in msg[:8]):
                reds[r.station].append((H(i, t), msg))
    end_t = max((H(i, e[-1][0]) for i, d in enumerate(ev) for e in [d["protocol.log"]] if e), default=0.0)
    stat = collections.Counter()
    if not have_ids:
        lines.append("no 'USER send ... | msg' lines: these logs come from a version without message fingerprints "
                     "(v33-v35, or v36 before 2026-11-03) - delivery cannot be followed message by message here. "
                     "Look for red lines (section 9) and DELIVER lines instead.")
    for s in sends:
        dl = delivers.get(s['id'], [])
        to = s['to']
        want = None if to == 'everyone' else ('E' if to.startswith('E') else to[-1])
        if want is None:
            got = sorted({d['at'] for d in dl})
            exp = sorted({r.station for r in runs if r.station not in (s['frm'], None)})
            kind = "ok" if set(exp) <= set(got) else ("partly (%s of %s)" % (",".join(got) or "-", ",".join(exp)))
            lat = max((d['t'] - s['t'] for d in dl), default=None)
        else:
            mine = [d for d in dl if d['at'] == want]
            other = [d for d in dl if d['at'] != want and d['at'] != s['frm']]
            if mine:
                kind = "ok" if len(mine) == 1 else "TWICE at %s" % want
                lat = mine[0]['t'] - s['t']
            elif other:
                kind = "shown at %s instead of %s" % (",".join(sorted({d['at'] for d in other})), want)
                lat = other[0]['t'] - s['t']
            elif want not in {r.station for r in runs}:
                kind = "receiver's log not given"
                lat = None
            else:
                told = [m for (t, m) in reds.get(s['frm'], []) if s['t'] - 1 <= t <= s['t'] + 600]
                if end_t - s['t'] < 60:
                    kind = "not arrived yet when the logs end (%.0f s later)" % (end_t - s['t'])
                elif told:
                    kind = "FAILED, the sender was told: %s" % short(clean(told[0]), 90)
                else:
                    kind = "LOST without a word"
                lat = None
        if kind == "ok" and lat is not None and lat > 60:
            kind = "ok but late"
        stat[kind.split(" (")[0].split(":")[0]] += 1
        if kind != "ok":
            lines.append("%s %s -> %s %s %d B%s msg %s: %s%s" % (
                hms(s['t']), s['frm'], to, s['kind'], s['n'], (" '%s'" % s['label']) if s['label'] else "", s['id'],
                kind, (" (%.0f s)" % lat) if lat is not None else ""))
        if kind.startswith("LOST"):
            R.find(0, "message %s from %s to %s at %s (%s, %d B) was LOST without a word: follow 'msg %s' in every "
                      "station's protocol.log" % (s['id'], s['frm'], to, hms(s['t']), s['kind'], s['n'], s['id']), "5.5")
        elif kind.startswith(("TWICE", "shown at")):
            R.find(1, "message %s from %s to %s at %s: %s" % (s['id'], s['frm'], to, hms(s['t']), kind), "5.5")
    for mid, dl in delivers.items():
        per = collections.Counter(d['at'] for d in dl)
        for at, n in per.items():
            if n > 1 and not any(s['id'] == mid for s in sends):
                lines.append("msg %s shown %d times at %s" % (mid, n, at))
    if sends:
        lines.insert(0, "%d messages sent by the users: %s" % (len(sends), ", ".join("%s %d" % kv for kv in
                                                                                     stat.most_common())))
        lat = [d['t'] - s['t'] for s in sends for d in delivers.get(s['id'], [])[:1]]
        if lat:
            lines.insert(1, "time to arrive: median %.1f s, longest %.1f s (on the hub's clock; clock estimates "
                            "are good to ~0.1 s)" % (statistics.median(lat), max(lat)))
    R.section("8. Messages, end to end (every user message by its fingerprint)", lines or ["no user messages"])

    # ---------------------------------------------------------------- 9. what the users saw in red / orange
    lines = []
    for i, r in enumerate(runs):
        seen = collections.OrderedDict()
        for t, _l, msg in ev[i]["protocol.log"]:
            if not msg.startswith("MSG "):
                continue
            col = re.search(r"\{([a-z]+)\}$", msg)
            colour = col.group(1) if col else None
            if colour in ('red', 'orange') or (colour is None and ("✗" in msg[:8] or "failed" in msg)):
                key = re.sub(r"\d+(\.\d+)?", "#", msg)[:150]
                if key not in seen:
                    seen[key] = [t, msg, 0, colour]
                seen[key][2] += 1
        for key, (t, msg, n, colour) in seen.items():
            lines.append("%s %-7s %3dx %-6s %s" % (hms(H(i, t)), r.name, n, colour or "", short(clean(msg), 200)))
            if colour == 'red':
                R.tl(H(i, t), r.station, "red line: " + short(clean(msg), 140))
    R.section("9. Red and orange lines in the windows (first time, how often)", lines or ["none"])

    # ---------------------------------------------------------------- 10. users' actions
    for i, r in enumerate(runs):
        for t, _l, msg in ev[i]["protocol.log"]:
            if msg.startswith("USER command"):
                R.tl(H(i, t), r.station, "USER pressed: " + msg[13:])
            if msg.startswith("START build"):
                R.tl(H(i, t), r.station, "app started (%s)" % r.build)
    return R


def render(R, runs):
    out = ["triage.py %s - report of %s" % (TRIAGE_VERSION, datetime.datetime.now().strftime("%Y-%m-%d %H:%M")), "",
           "How to use this report: read FINDINGS first (most serious first). Each finding names a section of "
           "docs/%s; go there for what it means and what to do. Times are on the hub's clock (section 1 shows "
           "each PC's clock offset)." % GUIDE, ""]
    out.append("=" * 100)
    out.append("FINDINGS")
    out.append("=" * 100)
    if not R.findings:
        out.append("  none - nothing abnormal was found by the automatic checks (read sections 4-9 anyway)")
    names = {0: "PROBLEM", 1: "WARNING", 2: "NOTE"}
    seen = set()
    for sev, text, ref in sorted(R.findings, key=lambda f: f[0]):
        if text in seen:
            continue
        seen.add(text)
        out.append("  %-8s %s%s" % (names[sev], text, ("   [guide %s]" % ref) if ref else ""))
    for title, lines in R.sections:
        out += ["", "=" * 100, title, "=" * 100]
        out += ["  " + l for l in lines]
    out += ["", "=" * 100, "TIMELINE (all stations, hub's clock; at most 400 events)", "=" * 100]
    tl = sorted(R.timeline, key=lambda e: e[0])
    if len(tl) > 400:
        tl = tl[:200] + [(tl[200][0], '-', "... %d events left out ..." % (len(tl) - 400))] + tl[-200:]
    for t, who, text in tl:
        out.append("  %s  %-2s %s" % (hms(t), who or "?", text))
    return "\n".join(out) + "\n"


def main(argv):
    every = "--all" in argv
    paths = [a for a in argv if not a.startswith("--")]
    if not paths:
        print(__doc__)
        return 2
    runs, notes = collect(paths, every)
    runs.sort(key=lambda r: (r.station != 'E', r.station or "?", r.stamp or ""))
    R = analyse(runs, notes)
    text = render(R, runs)
    first = os.path.abspath(paths[0])
    folder = first if os.path.isdir(first) and not os.path.isfile(os.path.join(first, "protocol.log")) \
        else os.path.dirname(first)
    target = os.path.join(folder, "triage_report.txt")
    try:
        with open(target, "w", encoding="utf-8") as f:
            f.write(text)
        where = "written to " + target
    except OSError as e:
        where = "could not write %s (%s)" % (target, e)
    try:
        sys.stdout.write(text)
    except UnicodeEncodeError:
        sys.stdout.write(text.encode("ascii", "replace").decode("ascii"))
    print("\n[triage] %s" % where)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
