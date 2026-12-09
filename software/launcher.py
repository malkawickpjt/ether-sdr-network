"""Ether - start a station without typing commands.

A small window that builds the same run_station.py command the team types by hand, shows it, and starts it in its
own console window (exactly as from the Radioconda Prompt).  It can also run preflight.py and open the dashboard.
Settings are remembered per PC in station_state/launcher_settings.json.

Start it from the desktop icon (make it once with:  python make_desktop_icon.py) or with:  python launcher.py
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(HERE, "station_state", "launcher_settings.json")

NODES = ["A", "B", "C", "D"]
# (v38, 28 Nov) the automatic speed tops out at 384k QPSK: on 27 Nov two of five 768k QPSK trials failed at once (one
# left the hub's receiver deaf for 2 min), a run set to 768k by hand lost 10-90 s of uplink at a time, and two of the
# hub SDR's drop-outs came at or right after 768k.  768k QPSK can still be added to the ladder or chosen by hand.
LADDER = "48000b,96000b,192000b,192000q,384000q"
OLD_LADDERS = ("48000b,96000b,192000b,192000q,384000q,768000q",)     # earlier defaults: replaced when loaded
MODES = [("48000b", "48 kS/s BPSK (8 kbit/s)"), ("96000b", "96 kS/s BPSK (16 kbit/s)"),
         ("192000b", "192 kS/s BPSK (32 kbit/s)"), ("192000q", "192 kS/s QPSK (85 kbit/s)"),
         ("384000q", "384 kS/s QPSK (171 kbit/s)"), ("768000q", "768 kS/s QPSK (341 kbit/s)")]
# (hub TX, hub RX) in Hz; the nodes use the same pair the other way round
BANDS = [("ism_wifi", "2.4 GHz licence-exempt (used on the radios 27 Nov): hub sends 2424.5 MHz, listens 2449.5 MHz",
          (2424.5e6, 2449.5e6)),
         ("ism", "2.4 GHz licence-exempt, hub listens higher up: 2424.5 / 2477.5 MHz (not tried on the radios)",
          (2424.5e6, 2477.5e6)),
         ("mobile", "3.4 / 1.8 GHz (as before 27 Nov - not licence-exempt)", (3400e6, 1800e6)),
         ("custom", "Other frequencies...", None)]
DEFAULTS = dict(role="hub", node="A", name="", sdr_ip="192.168.1.10", band="ism_wifi", hub_tx_mhz=2424.5,
                hub_rx_mhz=2449.5, automatic=True, ladder=LADDER, fixed_mode="48000b", nodes=["A", "B", "C"],
                auto_gain=True, rx_gain=50, tx_atten=0, pilot=True, packing=True, careful=False,
                failover=True, auto_hub=False, new_session=True)


def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            s.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
    except Exception:
        pass
    if str(s.get("ladder", "")).replace(" ", "") in OLD_LADDERS:
        s["ladder"] = LADDER                       # (v38) an earlier default ladder: the current one
    return s


def save_settings(s):
    try:
        os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
        with open(SETTINGS, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=1)
    except Exception:
        pass


def mhz(v):
    return ("%.4f" % v).rstrip("0").rstrip(".")


def station_args(s):
    """the run_station.py arguments for settings s (a dict like DEFAULTS)"""
    hub = s["role"] == "hub"
    a = ["hub"] if hub else ["node", "--node", s["node"]]
    if s["sdr_ip"].strip() and s["sdr_ip"].strip() != "192.168.1.10":
        a += ["--sdr-ip", s["sdr_ip"].strip()]
    if s["band"] in ("ism", "mobile"):
        a += ["--band", s["band"]]
    else:
        if s["band"] == "ism_wifi":
            htx, hrx = dict((k, f) for k, _, f in BANDS)["ism_wifi"]
        else:
            htx, hrx = float(s["hub_tx_mhz"]) * 1e6, float(s["hub_rx_mhz"]) * 1e6
        tx, rx = (htx, hrx) if hub else (hrx, htx)
        a += ["--tx-freq", "%se6" % mhz(tx / 1e6), "--rx-freq", "%se6" % mhz(rx / 1e6)]
    if hub:
        if s["auto_gain"]:
            a += ["--auto-gain"]
        else:
            a += ["--rx-gain-mode", "manual", "--rx-gain", "%g" % float(s["rx_gain"])]
    elif float(s["tx_atten"]) > 0:
        a += ["--tx-atten", "%g" % float(s["tx_atten"])]
    if s["pilot"]:
        a += ["--pilot-no-gate"] if hub else ["--pilot"]
    if s["automatic"]:
        ladder = s["ladder"].strip() or LADDER
        a += ["--adaptive-rate", "--rates", ladder, "--samp-rate", ladder.split(",")[0].rstrip("bq")]
    else:
        m = s["fixed_mode"]
        a += ["--samp-rate", m.rstrip("bq")] + (["--modulation", "qpsk"] if m.endswith("q") else [])
    if hub:
        a += ["--nodes", ",".join(n for n in NODES if n in s["nodes"]) or "A"]
    if not s["packing"]:
        a += ["--packing", "off"]
    if s["careful"] and hub:
        a += ["--rate-policy", "careful"]
    if s.get("failover") or s.get("auto_hub"):
        a += ["--failover"]                       # a node takes the hub role if the hub stops (every PC)
    if s.get("auto_hub"):
        a += ["--auto-hub"]                       # the hub role moves to the best-placed station (every PC)
    if hub and (s.get("failover") or s.get("auto_hub")) and s.get("new_session", True):
        a += ["--new-session"]                    # (v38) the hub starts at once, no listening for an acting hub
    if s.get("name", "").strip():
        a += ["--name", s["name"].strip()]
    return a


def preflight_args(s):
    return ["hub"] if s["role"] == "hub" else ["node", "--node", s["node"]]


def problems(s):
    """settings that would not work, in plain words"""
    out = []
    name = s.get("name", "").strip()
    if name and name.casefold() in ("a", "b", "c", "d", "e", "hub", "e (hub)", "broadcast", "you", "node",
                                    "everyone"):
        out.append("Choose a name that is not a station letter or 'Broadcast'.")
    if s.get("auto_hub") and s["role"] == "hub" and not s["auto_gain"]:
        out.append("Automatic hub choice needs the automatic receiver gain on the hub.")
    if s["role"] == "hub" and not s["nodes"]:
        out.append("Tick at least one node that takes part.")
    if s["band"] == "custom":
        try:
            t, r = float(s["hub_tx_mhz"]), float(s["hub_rx_mhz"])
            if not (70 <= t <= 6000 and 70 <= r <= 6000):
                out.append("Frequencies must lie between 70 and 6000 MHz.")
            elif abs(t - r) < 10:
                out.append("Keep the two frequencies at least 10 MHz apart.")
        except ValueError:
            out.append("Enter both frequencies in MHz.")
    if s["automatic"]:
        bad = [m for m in s["ladder"].split(",") if m.strip() and m.strip() not in dict(MODES)]
        if bad:
            out.append("Unknown speed in the ladder: %s" % ", ".join(bad))
    return out


def python_exe():
    """python.exe next to the pythonw.exe this window runs on (the stations need a console)"""
    exe = sys.executable
    d, b = os.path.split(exe)
    if b.lower() == "pythonw.exe" and os.path.exists(os.path.join(d, "python.exe")):
        return os.path.join(d, "python.exe")
    return exe


def open_console(title, script, args):
    """run 'python script args' in its own console window that stays open afterwards (like the Radioconda Prompt)"""
    cmd = [python_exe(), script] + args
    if sys.platform == "win32":
        line = subprocess.list2cmdline(cmd)
        subprocess.Popen('cmd.exe /k "title %s & %s"' % (title, line), cwd=HERE,
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
    else:
        subprocess.Popen(cmd, cwd=HERE)
    return cmd


def main():
    from PyQt5 import QtCore, QtGui, QtWidgets as W

    app = W.QApplication(sys.argv)
    app.setApplicationName("Ether")
    icon = os.path.join(HERE, "ether.ico")
    if os.path.exists(icon):
        app.setWindowIcon(QtGui.QIcon(icon))
    s = load_settings()

    win = W.QWidget()
    win.setWindowTitle("Ether v39 — start a station")
    lay = W.QVBoxLayout(win)
    lay.setSpacing(10)
    head = W.QLabel("<b style='font-size:15pt'>Ether</b>&nbsp;&nbsp;<span style='color:#666'>"
                    "polled-star SDR network</span>")
    lay.addWidget(head)

    # ---- this PC
    g1 = W.QGroupBox("This PC")
    f1 = W.QFormLayout(g1)
    role = W.QComboBox()
    role.addItem("Hub (E)", "hub")
    for n in NODES:
        role.addItem("Node %s" % n, n)
    sdr = W.QLineEdit(s["sdr_ip"])
    uname = W.QLineEdit(s["name"])
    uname.setMaxLength(16)
    uname.setPlaceholderText("optional - the others see e.g. 'Falcon (A)'")
    uname.setValidator(QtGui.QRegExpValidator(QtCore.QRegExp(r"[A-Za-z0-9 ._-]{0,16}")))
    f1.addRow("Station", role)
    f1.addRow("Your name", uname)
    f1.addRow("SDR address", sdr)
    lay.addWidget(g1)

    # ---- radio
    g2 = W.QGroupBox("Radio — the same on every PC")
    f2 = W.QFormLayout(g2)
    band = W.QComboBox()
    for k, label, _ in BANDS:
        band.addItem(label, k)
    ctx, crx = W.QDoubleSpinBox(), W.QDoubleSpinBox()
    for w_, v in ((ctx, s["hub_tx_mhz"]), (crx, s["hub_rx_mhz"])):
        w_.setRange(70, 6000)
        w_.setDecimals(3)
        w_.setSuffix(" MHz")
        w_.setValue(float(v))
    custom = W.QWidget()
    ch = W.QHBoxLayout(custom)
    ch.setContentsMargins(0, 0, 0, 0)
    ch.addWidget(W.QLabel("hub sends"))
    ch.addWidget(ctx)
    ch.addWidget(W.QLabel("listens"))
    ch.addWidget(crx)
    auto = W.QCheckBox("Automatic speed (climbs from 48 kS/s BPSK up the ladder)")
    ladder = W.QLineEdit(s["ladder"])
    fixed = W.QComboBox()
    for k, label in MODES:
        fixed.addItem(label, k)
    pilot = W.QCheckBox("Measure the SNR of every link (pilot symbols)")
    f2.addRow("Band", band)
    f2.addRow("", custom)
    f2.addRow("Speed", auto)
    f2.addRow("Ladder", ladder)
    f2.addRow("Fixed speed", fixed)
    f2.addRow("", pilot)
    lay.addWidget(g2)

    # ---- hub / node
    g3 = W.QGroupBox("Hub")
    f3 = W.QFormLayout(g3)
    nodebox = W.QWidget()
    nb = W.QHBoxLayout(nodebox)
    nb.setContentsMargins(0, 0, 0, 0)
    ticks = {}
    for n in NODES:
        ticks[n] = W.QCheckBox(n)
        nb.addWidget(ticks[n])
    nb.addStretch(1)
    again = W.QCheckBox("Automatic receiver gain (recommended)")
    rxg = W.QSpinBox()
    rxg.setRange(0, 71)
    rxg.setSuffix(" dB")
    f3.addRow("Nodes taking part", nodebox)
    f3.addRow("Receiver gain", again)
    f3.addRow("Fixed gain", rxg)
    lay.addWidget(g3)
    g4 = W.QGroupBox("Node")
    f4 = W.QFormLayout(g4)
    att = W.QComboBox()
    for v in (0, 10, 20, 30):
        att.addItem("%d dB" % v + (" (normal)" if v == 0 else ""), v)
    f4.addRow("TX attenuation", att)
    f4.addRow("", W.QLabel("<span style='color:#666'>Raise it only if the hub says this node is too loud.</span>"))
    lay.addWidget(g4)

    adv = W.QGroupBox("Advanced")
    adv.setCheckable(True)
    adv.setChecked(False)
    fa = W.QFormLayout(adv)
    packing = W.QCheckBox("Several chunks per packet at QPSK (packing) — same on every PC")
    careful = W.QCheckBox("Careful rate policy (hub: climb only on near loss-free links)")
    failover = W.QCheckBox("Hub failover: a node takes over if the hub stops — on every PC")
    autohub = W.QCheckBox("Choose the best-placed hub automatically (needs failover) — on every PC")
    newsess = W.QCheckBox("New session: the hub starts at once (untick only when restarting the hub after a node "
                          "took over)")
    fa.addRow(packing)
    fa.addRow(careful)
    fa.addRow(failover)
    fa.addRow(autohub)
    fa.addRow(newsess)
    lay.addWidget(adv)

    cmdview = W.QPlainTextEdit()
    cmdview.setReadOnly(True)
    cmdview.setFixedHeight(64)
    cmdview.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
    lay.addWidget(W.QLabel("Command"))
    lay.addWidget(cmdview)
    msg = W.QLabel("")
    msg.setWordWrap(True)
    lay.addWidget(msg)
    row = W.QHBoxLayout()
    bcheck = W.QPushButton("Check this PC")
    bdash = W.QPushButton("Dashboard")
    bstart = W.QPushButton("Start")
    bstart.setDefault(True)
    bstart.setMinimumWidth(120)
    row.addWidget(bcheck)
    row.addWidget(bdash)
    row.addStretch(1)
    row.addWidget(bstart)
    lay.addLayout(row)

    # ---- settings <-> widgets
    role.setCurrentIndex(0 if s["role"] == "hub" else 1 + NODES.index(s["node"]) if s["node"] in NODES else 1)
    band.setCurrentIndex(max(0, [k for k, _, _ in BANDS].index(s["band"]) if s["band"] in [k for k, _, _ in BANDS]
                             else 0))
    auto.setChecked(bool(s["automatic"]))
    fixed.setCurrentIndex(max(0, [k for k, _ in MODES].index(s["fixed_mode"])
                              if s["fixed_mode"] in dict(MODES) else 0))
    pilot.setChecked(bool(s["pilot"]))
    for n in NODES:
        ticks[n].setChecked(n in s["nodes"])
    again.setChecked(bool(s["auto_gain"]))
    rxg.setValue(int(s["rx_gain"]))
    att.setCurrentIndex(max(0, [0, 10, 20, 30].index(int(s["tx_atten"])) if int(s["tx_atten"]) in (0, 10, 20, 30)
                            else 0))
    packing.setChecked(bool(s["packing"]))
    careful.setChecked(bool(s["careful"]))
    failover.setChecked(bool(s["failover"]) or bool(s["auto_hub"]))
    autohub.setChecked(bool(s["auto_hub"]))
    newsess.setChecked(bool(s.get("new_session", True)))
    if not s["packing"] or s["careful"] or s["failover"] or s["auto_hub"]:
        adv.setChecked(True)

    def current():
        r = role.currentData()
        return dict(role="hub" if r == "hub" else "node", node=r if r != "hub" else s["node"], name=uname.text(),
                    sdr_ip=sdr.text(), band=band.currentData(), hub_tx_mhz=ctx.value(), hub_rx_mhz=crx.value(),
                    automatic=auto.isChecked(), ladder=ladder.text(), fixed_mode=fixed.currentData(),
                    nodes=[n for n in NODES if ticks[n].isChecked()], auto_gain=again.isChecked(),
                    rx_gain=rxg.value(), tx_atten=att.currentData(), pilot=pilot.isChecked(),
                    packing=packing.isChecked(), careful=careful.isChecked(),
                    failover=failover.isChecked() or autohub.isChecked(), auto_hub=autohub.isChecked(),
                    new_session=newsess.isChecked())

    def refresh(*_):
        c = current()
        hub = c["role"] == "hub"
        g3.setVisible(hub)
        g4.setVisible(not hub)
        custom.setVisible(c["band"] == "custom")
        ladder.setEnabled(c["automatic"])
        fixed.setEnabled(not c["automatic"])
        rxg.setEnabled(not c["auto_gain"])
        careful.setEnabled(hub)
        for w_ in (packing, careful, failover, autohub):
            w_.setVisible(adv.isChecked())
        if autohub.isChecked() and not failover.isChecked():
            failover.setChecked(True)                 # automatic hub choice runs on top of failover
        failover.setEnabled(not autohub.isChecked())
        newsess.setVisible(adv.isChecked() and hub and c["failover"])
        bad = problems(c)
        cmdview.setPlainText("python run_station.py " + subprocess.list2cmdline(station_args(c)))
        bstart.setEnabled(not bad)
        msg.setText("<span style='color:#b00'>%s</span>" % " ".join(bad) if bad else
                    "<span style='color:#666'>Start the hub first. Every PC needs the same band, speed, packing, "
                    "failover and hub-choice settings.%s</span>" % (" User names are not carried over when the hub "
                    "role moves." if c["failover"] and c.get("name") else ""))
        win.adjustSize()

    for w_ in (role, band, fixed, att):
        w_.currentIndexChanged.connect(refresh)
    for w_ in (auto, pilot, again, packing, careful, failover, autohub, newsess, *ticks.values()):
        w_.toggled.connect(refresh)
    adv.toggled.connect(refresh)
    for w_ in (sdr, ladder, uname):
        w_.textChanged.connect(refresh)
    for w_ in (ctx, crx, rxg):
        w_.valueChanged.connect(refresh)

    def start():
        c = current()
        save_settings(c)
        who = "Hub E" if c["role"] == "hub" else "Node %s" % c["node"]
        open_console("Ether %s" % who, "run_station.py", station_args(c))
        msg.setText("<span style='color:#060'>%s started in its own window. You can close this one.</span>" % who)
        bstart.setEnabled(False)
        QtCore.QTimer.singleShot(8000, refresh)

    def check():
        c = current()
        save_settings(c)
        open_console("Ether check", "preflight.py", preflight_args(c))

    def dash():
        subprocess.Popen([sys.executable, os.path.join(HERE, "dashboard.py")], cwd=HERE)

    bstart.clicked.connect(start)
    bcheck.clicked.connect(check)
    bdash.clicked.connect(dash)
    refresh()
    win.show()
    if "--selftest" in sys.argv:
        QtCore.QTimer.singleShot(200, app.quit)
    if "--screenshot" in sys.argv:                  # python launcher.py --screenshot file.png [node]
        i = sys.argv.index("--screenshot")
        if "node" in sys.argv[i + 2:]:
            role.setCurrentIndex(1)
        QtCore.QTimer.singleShot(400, lambda: (win.grab().save(sys.argv[i + 1]), app.quit()))
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
