"""
pilot_report.py - (v36) frame loss against SNR from the logs of a run with --pilot: the real "waterfall" curves of
the radios, per modulation, for the report and to calibrate the rate gate (docs/PILOT.md section 9).

    python pilot_report.py logs\\hub_20261105_141002              (a station's log folder)
    python pilot_report.py logs\\diag_hub_20261105_141002.zip      (or its diagnostics zip)
    python pilot_report.py logs\\nodeB_20261105_141010\\protocol.log

It reads
  * the hub's RATE-STATS lines (every 5 s with --adaptive-rate): per node and mode the uplink frame loss of the last
    20 s next to the uplink SNR the hub measured ("snr up") and the downlink SNR the node reported ("dn"), and
  * the hub's RATE-TRIAL lines (passed / FAILED): the loss of every node during a step-up trial next to its SNR,
  * every station's PILOT lines (every 30 s): the SNR of the frames it received and how many failed the CRC,
and writes pilot_<name>.csv (one row per measurement) next to the input, then prints a table of the loss per 1-dB
SNR bin.  With matplotlib installed it also draws pilot_<name>.png.  It changes nothing.
"""
import collections
import csv
import io
import os
import re
import sys
import zipfile

STATS = re.compile(r"^(\d\d:\d\d:\d\d)\.\d+ \w+\s+RATE-STATS (?P<mode>\d+ kS/s(?: QPSK)?) \(last [\d.]+ s\): (?P<rest>.*)$")
NODE = re.compile(r"(?P<node>[A-D]) ul (?P<ul>-|[\d.]+)%? \((?P<fr>\d+) fr\) dl (?P<dl>-|<=[\d.]+%) reply (?P<reply>-|\d+%)"
                  r"(?: snr up (?P<up>-|[\d.-]+)(?: \(n (?P<n>\d+), crc fail (?P<cf>\d+)%\))? dn (?P<dn>-|[\d.-]+))?")
PILOT_NODE = re.compile(r"^(\d\d:\d\d:\d\d)\.\d+ \w+\s+PILOT frames from (?P<who>.+?): SNR (?P<snr>[\d.-]+) dB .*?, "
                        r"(?P<n>\d+) frames, (?P<bad>\d+) failed the CRC \(last [\d.]+ s, at (?P<mode>\d+ kS/s(?: QPSK)?)\)")
TRIAL = re.compile(r"^(\d\d:\d\d:\d\d)\.\d+ \w+\s+RATE-TRIAL (?P<mode>\d+ kS/s(?: QPSK)?) (?P<res>passed|FAILED) after [\d.]+ s: "
                   r"(?P<rest>.*)$")
TRIAL_NODE = re.compile(r"(?P<node>[A-D]) (?P<rep>\d+)/(?P<polls>\d+) polls answered(?:, (?P<loss>[\d.]+)% of (?P<fr>\d+) "
                        r"frames lost)?(?:, max \d+ missed in a row)?(?:, SNR up (?P<up>-|[\d.-]+) / down "
                        r"(?P<dn>-|[\d.-]+) dB)?")
PILOT_HUB = re.compile(r"^(\d\d:\d\d:\d\d)\.\d+ \w+\s+PILOT Node (?P<node>[A-D]) at (?P<mode>\d+ kS/s(?: QPSK)?): uplink SNR "
                       r"(?P<snr>[\d.-]+) dB .*?, (?P<n>\d+) frames, (?P<bad>\d+) failed the CRC")


def read_log(path):
    """the protocol.log text of a folder, a zip or a file"""
    if os.path.isdir(path):
        path = os.path.join(path, "protocol.log")
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.endswith("protocol.log")]
            if not names:
                raise SystemExit("no protocol.log in %s" % path)
            return z.read(names[0]).decode("utf-8", errors="replace").splitlines(), path
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().splitlines(), path


def mode_of(text):
    rate = int(text.split()[0]) * 1000
    return rate, 2 if "QPSK" in text else 1


def num(x):
    if x is None or x in ("-", ""):
        return None
    return float(x.replace("<=", "").replace("%", ""))


def parse(lines):
    rows = []
    for l in lines:
        m = STATS.match(l)
        if m:
            rate, bps = mode_of(m.group('mode'))
            for seg in m.group('rest').split(" | "):
                n = NODE.search(seg)
                if not n:
                    continue
                rows.append({'time': m.group(1), 'source': 'RATE-STATS', 'rate': rate, 'bps': bps,
                             'link': n.group('node') + ' -> hub', 'frames': int(n.group('fr')),
                             'loss_pct': num(n.group('ul')), 'snr_db': num(n.group('up')),
                             'pilot_frames': int(n.group('n')) if n.group('n') else None,
                             'crc_fail_pct': num(n.group('cf')), 'other_dir_snr_db': num(n.group('dn')),
                             'dl_loss_pct': num(n.group('dl')), 'reply_pct': num(n.group('reply'))})
            continue
        m = TRIAL.match(l)
        if m:
            rate, bps = mode_of(m.group('mode'))
            for seg in re.split(r"; ", m.group('rest')):
                n = TRIAL_NODE.search(seg)
                if not n or n.group('up') is None:
                    continue
                rows.append({'time': m.group(1), 'source': 'TRIAL ' + m.group('res').lower(), 'rate': rate,
                             'bps': bps, 'link': n.group('node') + ' -> hub',
                             'frames': int(n.group('fr')) if n.group('fr') else 0, 'loss_pct': num(n.group('loss')),
                             'snr_db': num(n.group('up')), 'pilot_frames': None, 'crc_fail_pct': None,
                             'other_dir_snr_db': num(n.group('dn')), 'dl_loss_pct': None,
                             'reply_pct': 100.0 * int(n.group('rep')) / max(1, int(n.group('polls')))})
            continue
        for rx, link in ((PILOT_HUB, lambda g: g('node') + ' -> hub'), (PILOT_NODE, lambda g: 'hub -> this node')):
            m = rx.match(l)
            if m:
                rate, bps = mode_of(m.group('mode'))
                n, bad = int(m.group('n')), int(m.group('bad'))
                rows.append({'time': m.group(1), 'source': 'PILOT', 'rate': rate, 'bps': bps, 'link': link(m.group),
                             'frames': n, 'loss_pct': None, 'snr_db': float(m.group('snr')), 'pilot_frames': n,
                             'crc_fail_pct': 100.0 * bad / max(1, n), 'other_dir_snr_db': None,
                             'dl_loss_pct': None, 'reply_pct': None})
                break
    return rows


def table(rows):
    out = []
    for bps, name in ((1, "BPSK"), (2, "QPSK")):
        b = collections.defaultdict(lambda: [0, 0.0, 0, 0.0, 0])   # rows, loss*frames, frames, crcfail*n, n
        for r in rows:
            if r['bps'] != bps or r['snr_db'] is None:
                continue
            k = int(r['snr_db'] // 1)
            e = b[k]
            e[0] += 1
            if r['loss_pct'] is not None and r['frames']:
                e[1] += r['loss_pct'] * r['frames']
                e[2] += r['frames']
            if r['crc_fail_pct'] is not None and r['pilot_frames']:
                e[3] += r['crc_fail_pct'] * r['pilot_frames']
                e[4] += r['pilot_frames']
        if not b:
            continue
        out.append("%s: frame loss per 1-dB SNR bin (SNR at the decision point)" % name)
        out.append("   SNR dB | rows | protocol loss (frames)  | estimator CRC failures (frames)")
        for k in sorted(b):
            e = b[k]
            out.append("   %3d-%-3d | %4d | %6s %%  (%6d)      | %6s %%  (%6d)" % (
                k, k + 1, e[0], ("%.1f" % (e[1] / e[2])) if e[2] else "-", e[2],
                ("%.1f" % (e[3] / e[4])) if e[4] else "-", e[4]))
        out.append("")
    return out


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    for arg in sys.argv[1:]:
        lines, path = read_log(arg)
        rows = parse(lines)
        base = os.path.splitext(os.path.basename(os.path.normpath(arg)))[0]
        if base == "protocol":
            base = os.path.basename(os.path.dirname(os.path.abspath(arg)))
        folder = os.path.dirname(os.path.abspath(arg)) if not os.path.isdir(arg) else os.path.abspath(arg)
        out_csv = os.path.join(folder, "pilot_%s.csv" % base)
        print("%s: %d measurements (%d RATE-STATS, %d trial reports, %d PILOT)" % (path, len(rows),
              sum(1 for r in rows if r['source'] == 'RATE-STATS'), sum(1 for r in rows if r['source'].startswith('TRIAL')),
              sum(1 for r in rows if r['source'] == 'PILOT')))
        if not rows:
            print("   nothing to report: was the run made with --pilot (and --adaptive-rate for RATE-STATS)?")
            continue
        with open(out_csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print("   written: %s" % out_csv)
        for l in table(rows):
            print(l)
        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
            fig, ax = plt.subplots(figsize=(7, 4.5))
            for bps, name, mk in ((1, "BPSK", "o"), (2, "QPSK", "s")):
                pts = [(r['snr_db'], r['crc_fail_pct']) for r in rows if r['bps'] == bps and r['snr_db'] is not None
                       and r['crc_fail_pct'] is not None]
                if pts:
                    ax.scatter([p[0] for p in pts], [max(0.1, p[1]) for p in pts], marker=mk, label=name, alpha=0.6)
            ax.set_yscale("log")
            ax.set_xlabel("SNR at the decision point (dB)")
            ax.set_ylabel("frames that failed the CRC (%)")
            ax.set_title("Frame loss vs SNR - %s" % base)
            ax.grid(True, which="both", alpha=0.3)
            ax.legend()
            out_png = os.path.join(folder, "pilot_%s.png" % base)
            fig.tight_layout()
            fig.savefig(out_png, dpi=120)
            print("   drawn:   %s" % out_png)
        except Exception as e:
            print("   (no plot: %s - the CSV opens in Excel)" % type(e).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
