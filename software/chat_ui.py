"""
chat_ui.py - the chat window shared by hub.py (node E) and file_whatsappRING3.py (nodes A-D).   [v25]

All radio/protocol work runs in sdr_link (its own threads); this file is only the user interface:

  Send          text; tick "Urgent" first to send it ahead of everything else (shown in red at the receiver)
  Attach        a picture (scaled to 640 px, shown in the chat), a sound (played on arrival), or any other
                file (sent as a file)
  File          any file exactly as it is (zip, video, documents, a picture in full quality): it is saved
                in the received_files folder of the receiver, with a link in the chat
  Cancel        stops your own running transfers (shown while one is running)

Large files: the app tells you how long a file will take at the current speed and asks before sending
anything that takes more than a minute.  Text-like files are compressed (LZMA) automatically.
"""

import base64
import hashlib
import os
import re
import threading
import time

from PyQt5.QtCore import QBuffer, QByteArray, QIODevice, QObject, Qt, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices, QImage
from PyQt5.QtMultimedia import QMediaContent, QMediaPlayer
from PyQt5.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                             QMainWindow, QMessageBox, QProgressBar, QPushButton, QTextBrowser, QVBoxLayout,
                             QWidget)

import sdr_link as L

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGE_EXT = ('.jpg', '.jpeg', '.png', '.bmp', '.gif', '.webp')
AUDIO_EXT = ('.wav', '.mp3', '.ogg', '.m4a')
CONFIRM_ABOVE_S = 180.0         # ask before sending anything that takes longer than this (a picture rarely does)
OVERHEAD = 1.5                  # polling, ARQ, the second hop: real time is about this much more than air time
# (v37, 2026-11-20) files bigger than one message (~3 MB) are sent in parts, one after another, and put back together
# at the receiver.  Only this file changes: each part is an ordinary file message named PART_RE below.
BIG_FILE_MAX = 200 * 1024 * 1024
PART_RAW = L.MAX_SEND_PAYLOAD - 1024           # raw bytes per part (the file header and name fit in the rest)
PART_RE = re.compile(r"^~P([0-9a-f]{12})_(\d{3})of(\d{3})~(.*)$")
_parts_lock = threading.Lock()
PARTS_WAIT_MIN_S = 120.0       # (v38) after the last part: wait this long (at least) for the delivery reports


PATH_MAX = 240                  # (v33) Windows refuses paths longer than 260 characters (MAX_PATH)


def received_dir():
    """Where received files go: received_files next to the program - or, when that folder's path is so long that
    Windows would refuse the file names (2026-10-15: a 270-character path on node A, "No such file or directory"),
    a short folder in the user's home: SDR_received_files."""
    d = os.environ.get('SDR_RECV_DIR')
    if d:
        return d
    d = os.path.join(HERE, "received_files")
    if len(os.path.abspath(d)) > PATH_MAX - 60:
        d = os.path.join(os.path.expanduser("~"), "SDR_received_files")
    return d


def fit_path(d, name, k=1):
    """(v33) d/name (with _k before the extension when k > 1), the name shortened so that the whole path stays
    below PATH_MAX characters; the extension and the _k suffix are always kept"""
    stem, ext = os.path.splitext(name)
    ext = ext[:10]
    suffix = "_%d" % k if k > 1 else ""
    room = PATH_MAX - (len(os.path.abspath(d)) + 1) - len(ext) - len(suffix)
    if len(stem) > room:
        stem = stem[:max(4, room)]
    return os.path.join(d, stem + suffix + ext)


def open_new(path, data):
    """(v33) write data to a NEW file at path (never overwrite); if Windows refuses the path, save it in the short
    fallback folder instead.  Returns the path used."""
    d, name = os.path.split(path)
    tries = [d]
    alt = os.path.join(os.path.expanduser("~"), "SDR_received_files")
    if os.path.abspath(alt) != os.path.abspath(d):
        tries.append(alt)
    last = None
    for folder in tries:
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            last = e
            continue
        for k in range(1, 1000):
            p = fit_path(folder, name, k)
            try:
                with open(p, "xb") as f:
                    f.write(data)
                return p
            except FileExistsError:
                continue
            except OSError as e:          # path too long / not allowed here: try the fallback folder
                last = e
                L.log.warning("could not save %s (%s) - trying another folder", p, e)
                break
    raise last if last is not None else OSError("could not save %s" % name)


def encode_image(filepath):
    img = QImage(filepath)
    if img.isNull():
        return None
    img = img.scaled(640, 640, Qt.KeepAspectRatio)
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "JPG", 75)
    return bytes(ba)


def mode_memory_path(engine):
    """(v37) where a node remembers the mode it last heard the hub at (station_state, next to the program)"""
    return os.path.join(HERE, "station_state", "last_mode_%s.json" % L.node_name(engine.my_id))


def file_url(path):
    return QUrl.fromLocalFile(os.path.abspath(path)).toString()


def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def href(path):
    """href attribute value (double-quoted) for a local file: names may contain ' or & """
    return '"%s"' % esc(file_url(path)).replace('"', "&quot;")


class LinkSignals(QObject):
    # emitted from the engine / worker threads, delivered in the GUI thread (queued connections)
    sys_msg = pyqtSignal(str)
    text = pyqtSignal(int, str, bool, bool)
    media = pyqtSignal(int, str, bytes, bool, bool)
    file = pyqtSignal(int, bytes, bool, bool)
    file_saved = pyqtSignal(int, str, str, bool, bool, bool, str)   # src, name, path, ok, broadcast, urgent, note
    prepared = pyqtSignal(object)
    progress = pyqtSignal(str, int)
    status = pyqtSignal(str)
    outgoing = pyqtSignal(int)
    engine_changed = pyqtSignal()          # (v34) the station changed role (failover)
    delivery = pyqtSignal(object)          # (v38) who received a part of a big file
    names = pyqtSignal(object)             # (v38) the user names {station id: name}


STYLE = """
QTextBrowser { background: white; border: 1px solid #d0d0d0; border-radius: 6px; padding: 4px; }
QLineEdit { border: 1px solid #b8b8b8; border-radius: 13px; padding: 5px 10px; background: white; }
QPushButton { border: 1px solid #c4c4c4; border-radius: 12px; padding: 5px 12px; background: #f6f6f6; }
QPushButton:hover { background: #e8e8e8; }
QPushButton#send { background: #1f4e79; color: white; border: none; font-weight: bold; }
QPushButton#send:hover { background: #2a6299; }
QComboBox { border: 1px solid #c4c4c4; border-radius: 6px; padding: 3px 8px; background: white; }
"""


def now_tag():
    """(v39 polish) the time in front of a chat message"""
    return "<span style='color:#999; font-size:8pt;'>%s</span> " % time.strftime("%H:%M")


class ChatWindow(QMainWindow):
    """Subclasses set the title and destinations and create the engine (make_engine)."""

    def setWindowTitle(self, t):                      # (v39 polish) the header bar follows the window title
        super().setWindowTitle(t)
        h = self.__dict__.get('header')
        if h is not None:
            h.setText(esc(t))

    def __init__(self, title, dest_items, args, width=650):
        super().__init__()
        self.setWindowTitle(title)
        self.resize(width, 750)
        self.args = args

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        central.setStyleSheet(STYLE)                  # (v39 polish) rounded fields and buttons, white chat
        self.header = QLabel(esc(title))              # (v39 polish) a bar with the station and its role
        self.header.setStyleSheet("background: #1f4e79; color: white; font-weight: bold; font-size: 11pt; "
                                  "padding: 8px 12px; border-radius: 6px;")
        layout.addWidget(self.header)

        route = QHBoxLayout()
        route.addWidget(QLabel("Send To:"))
        self.dest_combo = QComboBox()
        self.dest_combo.addItems(dest_items)
        for i, txt in enumerate(dest_items):          # (v38) the address stays with the item; its text may change
            self.dest_combo.setItemData(i, (L.NODE_MAP[txt], txt))
        self.names = {}
        route.addWidget(self.dest_combo)
        route.addStretch()
        self.cancel_btn = QPushButton("✖ Cancel my transfers")
        self.cancel_btn.clicked.connect(self.cancel_transfers)
        self.cancel_btn.setVisible(False)
        route.addWidget(self.cancel_btn)
        # (v34) failover: "Hand over hub role" on the hub, "Take the hub role back" on hub E while it listens
        self.role_btn = QPushButton("Hand over hub role")
        self.role_btn.clicked.connect(self.role_button)
        self.role_btn.setVisible(False)
        route.addWidget(self.role_btn)
        # (v35) --auto-hub: on the station that runs the hub, measure the links now and choose the best hub
        self.autohub_btn = QPushButton("Choose best hub now")
        self.autohub_btn.setToolTip("Measure the links between the stations now and move the hub role to the "
                                    "best-placed station if that helps (docs/AUTOHUB.md)")
        self.autohub_btn.clicked.connect(lambda: self.link.submit('autohub'))
        self.autohub_btn.setVisible(False)
        route.addWidget(self.autohub_btn)
        layout.addLayout(route)
        # (v36e/v37) hub with --adaptive-rate: the mode - 'Automatic' or one chosen by hand - and what runs now
        mode_row = QHBoxLayout()
        self.rate_label = QLabel("Mode:")
        self.rate_combo = QComboBox()
        self.rate_combo.setToolTip("Automatic: the hub chooses the mode and tries faster ones by itself.\n"
                                   "A mode chosen here is kept - no automatic changes - until you choose another "
                                   "one or Automatic.\nThe nodes follow by themselves.")
        self.rate_combo.activated.connect(self.rate_chosen)
        self.rate_now = QLabel("")
        self.rate_now.setStyleSheet("color: #444;")
        for w in (self.rate_label, self.rate_combo, self.rate_now):
            w.setVisible(False)
        self._rate_modes = None
        self._rate_choice = None
        mode_row.addWidget(self.rate_label)
        mode_row.addWidget(self.rate_combo)
        mode_row.addWidget(self.rate_now)
        mode_row.addStretch()
        # (v39, 1 Dec) system messages ([System], mode changes, AES, failover ...) in their own panel under the
        # chat, or in the chat as before.  The panel always keeps all of them, so ticking the box shows the history.
        self.sys_box = QCheckBox("System messages in their own panel")
        self.sys_box.setToolTip("Ticked: the [System], [Security], [Rate], [Network], [Failover] and [Version] lines go\n"
                                "to the panel under the chat. The chat keeps messages, files and their \u2713 / \u2717 lines.\n"
                                "Not ticked: everything appears in the chat, as in v38.")
        self.sys_box.setChecked(os.environ.get('ETHER_SYS_IN_CHAT', '') != '1')
        mode_row.addWidget(self.sys_box)
        layout.addLayout(mode_row)

        self.chat_display = QTextBrowser()
        # links (received files) open with the default program; QTextBrowser would otherwise try to show
        # a file: link itself (it only hands http links to the system)
        self.chat_display.setOpenLinks(False)
        self.chat_display.anchorClicked.connect(self.open_link)
        layout.addWidget(self.chat_display, 3)
        self.sys_label = QLabel("System messages")
        self.sys_label.setStyleSheet("color: #666;")
        self.sys_display = QTextBrowser()             # (v39) see sys_box
        self.sys_display.setOpenLinks(False)
        self.sys_display.anchorClicked.connect(self.open_link)
        self.sys_display.setStyleSheet("background: #f4f4f4; font-size: 8pt;")
        layout.addWidget(self.sys_label)
        layout.addWidget(self.sys_display, 1)
        self.sys_box.toggled.connect(self.sys_panel_toggled)
        self.sys_panel_toggled(self.sys_box.isChecked())

        self.rx_bar = QProgressBar()
        self.rx_bar.setVisible(False)
        layout.addWidget(self.rx_bar)

        inp = QHBoxLayout()
        self.text_input = QLineEdit()
        self.text_input.returnPressed.connect(self.send_text)
        self.urgent_box = QCheckBox("Urgent")
        self.urgent_box.setToolTip("Send the next message ahead of everything else")
        self.send_btn = QPushButton("Send")
        self.send_btn.setObjectName("send")
        self.send_btn.clicked.connect(self.send_text)
        self.attach_btn = QPushButton("\U0001F4CE Attach")
        self.attach_btn.setToolTip("Picture (shown in the chat), sound (played), or any other file")
        self.attach_btn.clicked.connect(self.send_file)
        self.file_btn = QPushButton("\U0001F4C1 File")
        self.file_btn.setToolTip("Send any file exactly as it is (zip, video, documents, full-quality pictures)")
        self.file_btn.clicked.connect(self.send_raw_file)
        inp.addWidget(self.text_input)
        inp.addWidget(self.urgent_box)
        inp.addWidget(self.send_btn)
        inp.addWidget(self.attach_btn)
        inp.addWidget(self.file_btn)
        layout.addLayout(inp)

        self.status_label = QLabel("Starting...")
        self.status_label.setStyleSheet("color: gray;")
        layout.addWidget(self.status_label)

        self.player = QMediaPlayer()

        self.sig = LinkSignals()
        self.sig.sys_msg.connect(self.add_sys)
        self.sig.text.connect(self.display_text)
        self.sig.media.connect(self.render_media)
        self.sig.file.connect(self.on_file)
        self.sig.file_saved.connect(self.show_file)
        self.sig.prepared.connect(self.on_prepared)
        self.sig.progress.connect(self.update_bar)
        self.sig.status.connect(self.status_label.setText)
        self.sig.outgoing.connect(lambda n: self.cancel_btn.setVisible(n > 0))
        self.sig.engine_changed.connect(self.on_engine_changed)
        self.sig.delivery.connect(self._parts_delivery)
        self.sig.names.connect(self.on_names)

        self.phy = L.phy_from_args(args)
        self.engine = self.make_engine(self.phy)
        self.link = L.RadioLink(self.engine, tx_addr=args.tx, rx_addr=args.rx, status_cb=self.sig.status.emit)
        self.link.on_engine = lambda e: self.sig.engine_changed.emit()     # (v34) called in the engine thread
        rates = L.rates_from_args(args, self.phy)
        if rates:
            self.link.enable_adaptive(rates)          # (v27) run_station.py --adaptive-rate
        self.__dict__['_title0'] = title
        e0 = self.engine
        if not isinstance(e0, L.HubEngine) and hasattr(e0, 'mode_file'):
            e0.mode_file = mode_memory_path(e0)        # (v37) a node remembers the hub's mode across runs
        self.link.start()
        self.on_engine_changed()                      # (v34) title and role button for the engine it starts with
        self.rate_timer = QTimer(self)                # (v37) the mode line on the hub follows the engine
        self.rate_timer.timeout.connect(self.refresh_rate)
        self.rate_timer.start(1000)
        self.add_sys(self.start_text(self.phy))
        if getattr(args, 'failover', False) and getattr(self.engine, 'fo', None) is None:
            self.add_sys("<span style='color:red;'><i>[Failover] %s.</i></span>"
                                     % L.FAILOVER_NEEDS_LAUNCHER)
        if getattr(args, 'auto_hub', False) and not getattr(args, 'failover', False):
            self.add_sys("<span style='color:red;'><i>[Auto hub] %s.</i></span>"
                                     % L.AUTOHUB_NEEDS_FAILOVER)          # (v35)
        self.add_sys("<i>[System] Received files are saved in <a href=%s>%s</a>.</i>"
                                 % (href(received_dir()), esc(received_dir())))
        name = L.clean_name(getattr(args, 'name', "") or "")
        if getattr(args, 'name', ""):
            if name:
                self.link.submit('name', name)            # (v38) shown to the others as "Name (A)"
            else:
                self.add_sys("<span style='color:orange;'><i>[Name] '%s' cannot be used as a name "
                                         "(letters, digits, space . _ - only, not a station letter).</i></span>"
                                         % esc(args.name))

    # ---------------------------------------------------------------- (v34) the engine can change (failover)
    @property
    def engine(self):
        link = self.__dict__.get('link')
        return link.engine if link is not None else self.__dict__.get('_engine0')

    @engine.setter
    def engine(self, e):
        self.__dict__['_engine0'] = e

    def on_engine_changed(self):
        """GUI thread: the station now runs another role - title and the role button follow"""
        e = self.engine
        base = self.__dict__.setdefault('_title0', getattr(self, 'title', None) or self.windowTitle_text())
        if self.__dict__.get('_title_name'):
            base = "%s · %s" % (base, self.__dict__['_title_name'])      # (v38) the user name
        if isinstance(e, L.SniffEngine):
            return                                    # (v35) a listening turn of ~10 s: keep the title as it was
        if isinstance(e, L.ActingHubEngine):
            self.setWindowTitle(base + " - ACTING HUB")
        elif isinstance(e, L.MemberEngine):
            self.setWindowTitle(base + " - member (a node runs the hub)")
        elif isinstance(e, L.ListenerEngine):
            self.setWindowTitle(base + " - listening")
        else:
            self.setWindowTitle(base)
        self.update_role_button()
        self.update_rate_combo()

    def windowTitle_text(self):
        return self.__dict__.get('title', "")

    def update_role_button(self):
        e = self.engine
        fo = getattr(e, 'fo', None)
        self.autohub_btn.setVisible(bool(fo is not None and getattr(fo, 'auto_hub', False)
                                         and isinstance(e, L.HubEngine)))
        if fo is None:
            self.role_btn.setVisible(False)
        elif isinstance(e, L.ListenerEngine):
            self.role_btn.setText("Take the hub role back")
            self.role_btn.setVisible(True)
        elif isinstance(e, L.HubEngine) and not isinstance(e, L.ActingHubEngine):
            self.role_btn.setText("Hand over hub role")
            self.role_btn.setVisible(True)
        else:
            self.role_btn.setVisible(False)

    def update_rate_combo(self):
        """(v36e) the mode chooser: on a station that runs the hub with --adaptive-rate"""
        e = self.engine
        modes = list(getattr(e, 'rates', None) or [])
        show = isinstance(e, L.HubEngine) and len(modes) > 1
        for w in (self.rate_label, self.rate_combo, self.rate_now):
            w.setVisible(show)
        if show and modes != self._rate_modes:
            self._rate_modes = modes
            self.rate_combo.clear()
            self.rate_combo.addItem("Automatic")
            for m in modes:
                self.rate_combo.addItem(L.mode_label(m))        # (v37) '192 kS/s BPSK, 31 kbit/s'
            self.rate_combo.setCurrentIndex(0)
        self.refresh_rate()

    def refresh_rate(self):
        """(v37) every second: what runs now, and the chooser shows the engine's choice (it may have gone back
        by itself when no node could follow a mode chosen by hand)"""
        e = self.engine
        if not isinstance(e, L.HubEngine) or not self._rate_modes:
            return
        try:
            self.rate_now.setText("now: " + e.rate_state_text(self.link.clock()))    # the engine's clock
            man = e.manual_mode()
        except Exception:
            return
        idx = 0 if man is None else (self._rate_modes.index(man) + 1 if man in self._rate_modes else 0)
        if time.monotonic() - getattr(self, '_rate_chosen_t', -1e9) < 3.0:
            return                     # the engine has not taken the new choice yet: do not show the old one
        if man != self._rate_choice and self.rate_combo.currentIndex() != idx:
            self.rate_combo.setCurrentIndex(idx)
        self._rate_choice = man

    def rate_chosen(self, i):
        modes = self._rate_modes or []
        choice = None if i <= 0 or i > len(modes) else modes[i - 1]
        L.log.warning("USER rate choice: %s", "automatic" if choice is None else L.mode_text(choice))
        self._rate_choice = choice
        self._rate_chosen_t = time.monotonic()
        self.link.submit('rate', choice)

    def role_button(self):
        e = self.engine
        self.link.submit('takeback' if isinstance(e, L.ListenerEngine) else 'handover')

    # ---------------------------------------------------------------- to be provided by the subclass
    def make_engine(self, phy):
        raise NotImplementedError

    # ---------------------------------------------------------------- (v39) system messages: panel or chat
    def add_sys(self, html):
        # lines that start with a [Tag] ([System], [Security], [Rate], [Network], [Failover], [Version] ...) are
        # about the network; the others (✓ Delivered, ✗ failed, ✖ cancelled, too large ...) are about your own
        # messages and files and stay in the chat in both settings
        plain = re.sub(r"<[^>]+>", "", html).lstrip()
        if not plain.startswith("["):
            if plain.startswith("\u2713"):               # (v39 polish) ✓ / ✓✓ lines: small, under the message
                html = "<span style='font-size:8pt;'>&nbsp;&nbsp;&nbsp;%s</span>" % html
            self.chat_display.append(html)
            return
        self.sys_display.append(html)
        if not self.sys_box.isChecked():
            self.chat_display.append(html)

    def sys_panel_toggled(self, on):
        self.sys_label.setVisible(bool(on))
        self.sys_display.setVisible(bool(on))

    def start_text(self, phy):
        return "<i>[System] Started. PHY: %s.</i>" % phy.describe()

    # ---------------------------------------------------------------- engine -> GUI (engine thread)
    def _emit(self, kind, *a):
        if kind == 'sys':
            self.sig.sys_msg.emit(a[0])
        elif kind == 'text':
            self.sig.text.emit(a[0], a[1], a[2], bool(a[3]) if len(a) > 3 else False)
        elif kind == 'media':
            self.sig.media.emit(a[0], a[1], a[2], a[3], bool(a[4]) if len(a) > 4 else False)
        elif kind == 'file':
            self.sig.file.emit(a[0], a[1], a[2], bool(a[3]))
        elif kind == 'progress':
            self.sig.progress.emit(a[0], a[1])
        elif kind == 'outgoing':
            self.sig.outgoing.emit(a[0])
        elif kind == 'delivery':
            self.sig.delivery.emit(a[0])
        elif kind == 'names':
            self.sig.names.emit(a[0])

    # ---------------------------------------------------------------- helpers
    def estimate_s(self, nbytes):
        phy = self.engine.phy                        # (v27) the rate in use now (it may have been switched)
        # (v38) the air time of a chunk: t_chunk is a quarter of a 4-chunk packet at the packed QPSK modes
        return (nbytes + 100) / float(L.PAYLOAD_SIZE) * getattr(phy, 't_chunk', phy.t_frame) * OVERHEAD

    def _dest(self):
        dest_str = self.dest_combo.currentText()
        data = self.dest_combo.currentData()
        return (data[0] if data else L.NODE_MAP[dest_str]), dest_str

    # ---------------------------------------------------------------- (v38, 27 Nov) user names
    def label(self, nid):
        """'Falcon (A)', 'Orion (hub E)', or the plain station name when it has no user name"""
        name = self.names.get(nid)
        if not name:
            return L.node_name(nid)
        return "%s (hub E)" % name if nid == L.HUB_ID else "%s (%s)" % (name, L.node_name(nid))

    def on_names(self, names):
        """GUI thread: the hub's list of user names changed"""
        self.names = {int(k): v for k, v in names.items() if v}
        for i in range(self.dest_combo.count()):
            data = self.dest_combo.itemData(i)
            if data:
                nid, base = data
                self.dest_combo.setItemText(i, base if nid == L.BROADCAST else self.label(nid))
        base = self.__dict__.get('_title0') or ""
        me = self.engine.my_id if self.engine is not None else None
        if base and me in self.names:
            self.__dict__['_title_name'] = self.names[me]
        else:
            self.__dict__.pop('_title_name', None)
        self.on_engine_changed()

    def _take_urgent(self):
        urgent = self.urgent_box.isChecked()
        self.urgent_box.setChecked(False)
        return urgent

    def _confirm_long(self, what, nbytes):
        secs = self.estimate_s(nbytes)
        if secs <= CONFIRM_ABOVE_S:
            return True
        r = QMessageBox.question(
            self, "Send a large file?",
            "%s is %s. At the current speed (%s) it will take about %s, and it slows down other transfers "
            "while it runs (chat messages still go first).\n\nSend it?"
            % (what, L.fmt_bytes(nbytes), self.engine.phy.describe_short(), L.fmt_dur(secs)),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if r != QMessageBox.Yes:
            self.chat_display.append("<i>Not sent: %s.</i>" % esc(what))
            return False
        return True

    def _too_large(self, what, nbytes, extra=""):
        self.chat_display.append("<span style='color:red;'><i>✗ %s is too large to send: %s%s. The limit is %s "
                                 "per message. Split it (e.g. a multi-part zip) and send the parts.</i></span>"
                                 % (esc(what), L.fmt_bytes(nbytes), extra, L.fmt_bytes(L.MAX_SEND_PAYLOAD)))

    # ---------------------------------------------------------------- GUI actions
    def send_text(self):
        text = self.text_input.text().strip()
        if not text:
            return
        dest, dest_str = self._dest()
        urgent = self._take_urgent()
        tag = "<span style='color:red;'><b>[URGENT]</b></span> " if urgent else ""
        self.chat_display.append(now_tag() + "<b style='color:#1f4e79;'>You (to %s):</b> %s%s" % (dest_str, tag, esc(text)))
        self.text_input.clear()
        self.link.submit('send', dest, b'TXT!' if urgent else b'TXT:', text.encode('utf-8'))

    def send_file(self):
        """Attach: pictures and sounds as before (picture scaled, sound played on arrival), anything else as a file."""
        filepath, _ = QFileDialog.getOpenFileName(self, "Select File to Send")
        if not filepath:
            return
        ext = os.path.splitext(filepath)[1].lower()
        if ext in AUDIO_EXT:
            try:
                with open(filepath, "rb") as f:
                    payload = f.read(L.MAX_SEND_PAYLOAD + 1)
            except OSError as e:
                self.chat_display.append("<span style='color:red;'><i>Could not read %s: %s</i></span>"
                                         % (esc(filepath), esc(e)))
                return
            if len(payload) > L.MAX_SEND_PAYLOAD:     # (v37) a long recording: as a file, in parts
                self._send_as_file(filepath)
                return
            self._send_media(b'AUD:', "Audio", os.path.basename(filepath), payload)
            return
        payload = encode_image(filepath)
        if payload is None:                      # not a picture: send it as a file
            self._send_as_file(filepath)
            return
        self._send_media(b'IMG:', "Image", os.path.basename(filepath), payload)

    def send_raw_file(self):
        filepath, _ = QFileDialog.getOpenFileName(self, "Select any file to send as it is")
        if filepath:
            self._send_as_file(filepath)

    def _send_media(self, header, kind, name, payload):
        if len(payload) > L.MAX_SEND_PAYLOAD:
            self._too_large(name, len(payload))
            return
        if not self._confirm_long(name, len(payload)):
            return
        dest, dest_str = self._dest()
        urgent = self._take_urgent()
        if urgent:
            header = L.urgent_header(header)
        self.chat_display.append(now_tag() + "<b style='color:#1f4e79;'>You (to %s):</b> %s<i>[Sending %s, %s, about %s...]</i>"
                                 % (dest_str, "<span style='color:red;'><b>[URGENT]</b></span> " if urgent else "",
                                    kind, L.fmt_bytes(len(payload)), L.fmt_dur(self.estimate_s(len(payload)))))
        self.link.submit('send', dest, header, payload, {'label': name})

    def _send_as_file(self, filepath):
        name = os.path.basename(filepath)
        try:
            size = os.path.getsize(filepath)
        except OSError as e:
            self.chat_display.append("<span style='color:red;'><i>Could not read %s: %s</i></span>"
                                     % (esc(filepath), esc(e)))
            return
        if size > BIG_FILE_MAX:
            self.chat_display.append("<span style='color:red;'><i>✗ %s is too large to send: %s. Files up to %s "
                                     "are sent (in parts of %s).</i></span>" % (esc(name), L.fmt_bytes(size),
                                     L.fmt_bytes(BIG_FILE_MAX), L.fmt_bytes(PART_RAW)))
            return
        dest, dest_str = self._dest()
        urgent = self._take_urgent()
        if size > PART_RAW:                     # (v37) in parts, one after another
            self._send_in_parts(filepath, name, size, dest, dest_str, urgent)
            return
        if size > 256 * 1024:
            self.chat_display.append("<i>Preparing %s (%s)...</i>" % (esc(name), L.fmt_bytes(size)))
        job = {'path': filepath, 'name': name, 'size': size, 'dest': dest, 'dest_str': dest_str, 'urgent': urgent}
        threading.Thread(target=self._pack_worker, args=(job,), name="pack-file", daemon=True).start()

    def _pack_worker(self, job):
        """Worker thread: read, hash and (if it helps) compress the file, then hand it back to the GUI thread."""
        try:
            with open(job['path'], "rb") as f:
                data = f.read(L.FILE_RAW_MAX + 1)
            body, info = L.pack_file(job['name'], data)
            job.update(ok=True, body=body, info=info)
            L.log.info("FILE-PACKED '%s': %d bytes -> %d bytes to send%s, sha256 %s", info['name'], info['raw'],
                       info['sent'], " (LZMA)" if info['lzma'] else "", info['sha'][:16])
        except Exception as e:
            L.log.exception("preparing %s", job.get('path'))
            job.update(ok=False, error="%s: %s" % (type(e).__name__, e))
        self.sig.prepared.emit(job)

    def on_prepared(self, job):
        if not job.get('ok'):
            self.chat_display.append("<span style='color:red;'><i>✗ Could not prepare %s: %s</i></span>"
                                     % (esc(job['name']), esc(job.get('error'))))
            if job.get('k'):
                self._parts_stop(job['k'], "part %d could not be read" % job['k'])   # (v37)
            return
        info, body = job['info'], job['body']
        packed = (" (compressed from %s)" % L.fmt_bytes(info['raw'])) if info['lzma'] else ""
        if len(body) > L.MAX_SEND_PAYLOAD:
            self._too_large(info['name'], info['raw'], packed.replace("from", "to " + L.fmt_bytes(len(body)) + " from")
                            if info['lzma'] else "")
            return
        if job.get('part'):
            pf = getattr(self, '_parts_file', None)
            if pf is None or pf['fid'] != job['fid']:
                L.log.info("FILE-PART %d/%d of '%s' not sent (stopped or cancelled meanwhile)", job['k'], job['n'],
                           job['name'])
                return
            again = (" to %s again" % L.names_text([job['dest']])) if job.get('repair') else ""
            self.chat_display.append("<i>Sending part %d of %d of %s%s (%s)...</i>" % (
                job['k'], job['n'], esc(job['name']), again, L.fmt_bytes(len(body))))
            if job.get('repair'):
                pf['wait'].add((job['k'], job['dest']))
            elif job['dest'] == L.BROADCAST:
                pf['wait'].add(job['k'])         # (v38) its delivery report says who got it
            pf['idle_t'] = time.time()
            self.link.submit('send', job['dest'], b'FIL!' if job['urgent'] else b'FIL:', body,
                             {'label': info['name'], 'part': (job['fid'], job['k'], job['n'])})
            return
        if not self._confirm_long(info['name'], len(body)):
            return
        urgent = job['urgent']
        self.chat_display.append(now_tag() + "<b style='color:#1f4e79;'>You (to %s):</b> %s\U0001F4C1 <i>%s, %s%s - about %s...</i>"
                                 % (job['dest_str'], "<span style='color:red;'><b>[URGENT]</b></span> " if urgent else "",
                                    esc(info['name']), L.fmt_bytes(len(body)), packed,
                                    L.fmt_dur(self.estimate_s(len(body)))))
        self.link.submit('send', job['dest'], b'FIL!' if urgent else b'FIL:', body, {'label': info['name']})

    # ---------------------------------------------------------------- (v37) big files in parts
    def _send_in_parts(self, filepath, name, size, dest, dest_str, urgent):
        cur = getattr(self, '_parts_file', None)
        if cur is not None:
            # one big file at a time: a second one would interleave with the first and both would take twice as long
            where = (" (part %d of %d)" % (cur['k'], cur['n'])) if not cur.get('repairing') and self._parts_q else ""
            self.chat_display.append("<span style='color:orange;'><i>%s is still being sent%s. Send %s "
                                     "when it has finished, or Cancel it first.</i></span>"
                                     % (esc(cur['name']), where, esc(name)))
            return
        n = (size + PART_RAW - 1) // PART_RAW
        if n > 999:
            self._too_large(name, size)
            return
        try:
            mtime = os.path.getmtime(filepath)
        except OSError:
            mtime = 0
        key = (os.path.abspath(filepath), size, mtime, dest)
        resume = getattr(self, '_parts_resume', {}).get(key)
        first = resume['k'] if resume else 1
        left = size - (first - 1) * PART_RAW
        if not self._confirm_long(name + (" (in %d parts)" % n if first == 1 else
                                          " (parts %d to %d of %d)" % (first, n, n)), left):
            return
        if resume:
            fid = resume['fid']
        else:
            try:
                h = hashlib.sha256()
                with open(filepath, "rb") as f:
                    for blk in iter(lambda: f.read(1 << 20), b""):
                        h.update(blk)
            except OSError as e:
                self.chat_display.append("<span style='color:red;'><i>Could not read %s: %s</i></span>"
                                         % (esc(filepath), esc(e)))
                return
            fid = h.hexdigest()[:12]
        self._parts_q = [{'path': filepath, 'name': name, 'k': k, 'n': n, 'fid': fid, 'dest': dest,
                          'dest_str': dest_str, 'urgent': urgent} for k in range(first, n + 1)]
        self._parts_file = {'key': key, 'name': name, 'n': n, 'k': first, 'fid': fid, 'dest_str': dest_str,
                            'path': filepath, 'dest': dest, 'urgent': urgent,
                            'wait': set(),       # (v38) delivery reports still to come: part k, or (k, node) of a repair
                            'repair': {},        # (v38) (k, node) -> True / False / None (not known yet)
                            'idle_t': time.time()}
        self._parts_busy = False
        self._parts_last = 0.0
        L.log.info("FILE-PARTS '%s': %d bytes in %d parts of up to %d bytes, id %s, to %s%s", name, size, n, PART_RAW,
                   fid, dest_str, (", continuing from part %d" % first) if first > 1 else "")
        if first > 1:
            self.chat_display.append(now_tag() + "<b style='color:#1f4e79;'>You (to %s):</b> \U0001F4C1 <i>%s - continuing from part %d of %d (the "
                                     "receiver keeps the parts it has), about %s...</i>"
                                     % (dest_str, esc(name), first, n, L.fmt_dur(self.estimate_s(left))))
        else:
            self.chat_display.append(now_tag() + "<b style='color:#1f4e79;'>You (to %s):</b> \U0001F4C1 <i>%s, %s - sent in %d parts one after another, "
                                     "about %s in all...</i>" % (dest_str, esc(name), L.fmt_bytes(size), n,
                                                                 L.fmt_dur(self.estimate_s(size))))
        if not hasattr(self, '_parts_timer'):
            self._parts_timer = QTimer(self)
            self._parts_timer.timeout.connect(self._parts_tick)
            self._parts_timer.start(1000)
            self.sig.outgoing.connect(self._parts_outgoing)
            self.sig.sys_msg.connect(self._parts_watch)
        self._parts_out = 0
        self._parts_next()

    def _parts_outgoing(self, n):
        self._parts_out = n
        if n == 0 and getattr(self, '_parts_busy', False):
            self._parts_busy = False
            QTimer.singleShot(500, self._parts_next)

    def _parts_tick(self):
        # a fallback: the previous part has left this station (no long transfer of ours is running)
        if getattr(self, '_parts_file', None) is not None and self._parts_out == 0 and \
                time.time() - self._parts_last > 15:
            self._parts_busy = False
            self._parts_next()

    def _parts_next(self):
        pf = getattr(self, '_parts_file', None)
        if pf is None or self._parts_busy:
            return
        q = self._parts_q
        if not q:
            # the last part has left this station: (v38) wait for the delivery reports of a broadcast - a part a
            # node missed is sent to that node again
            wait_s = max(PARTS_WAIT_MIN_S, self.estimate_s(PART_RAW))
            if pf['wait'] and time.time() - pf['idle_t'] < wait_s:
                return
            if pf['wait']:
                L.log.warning("FILE-PARTS '%s' (id %s): no delivery report for %s after %.0f s - not waiting longer",
                              pf['name'], pf['fid'], sorted(pf['wait'], key=str), wait_s)
            self._parts_finish(pf)
            return
        job = q.pop(0)
        pf['k'] = job['k']
        pf['repairing'] = bool(job.get('repair'))
        self._parts_busy = True
        self._parts_last = time.time()
        threading.Thread(target=self._part_worker, args=(job,), name="pack-part", daemon=True).start()

    def _parts_finish(self, pf):
        rep = pf['repair']
        missing = {}
        for (k, node), ok in sorted(rep.items()):
            if not ok:
                missing.setdefault(node, []).append(k)
        L.log.info("FILE-PARTS '%s' (id %s): all %d parts handed over%s", pf['name'], pf['fid'], pf['n'],
                   ("; sent again: %s" % ", ".join("part %d to %s %s" % (k, L.node_name(d), "OK" if ok else "FAILED")
                                                   for (k, d), ok in sorted(rep.items()))) if rep else "")
        getattr(self, '_parts_resume', {}).pop(pf['key'], None)
        self._parts_file = None
        self._parts_busy = False
        for node, ks in sorted(missing.items()):
            self.chat_display.append("<span style='color:orange;'><i>%s: %s is still missing part%s %s of %d. Send the "
                                     "file to %s to complete it.</i></span>"
                                     % (esc(pf['name']), L.names_text([node]), "s" if len(ks) > 1 else "",
                                        ", ".join(str(k) for k in ks), pf['n'], L.names_text([node])))
        if rep and not missing:
            self.chat_display.append("<span style='color:green;'><i>✓ %s: the missed part%s arrived - every node has "
                                     "all %d parts.</i></span>" % (esc(pf['name']), "s" if len(rep) > 1 else "",
                                                                   pf['n']))

    def _parts_delivery(self, d):
        """(v38) the delivery report of one part.  For a broadcast: every node that got any part of the file should get
        every part - a part a node missed (it did not answer, or it was offline when the part was sent) is queued for
        that node again, after the remaining parts.  For a part sent again: whether it arrived."""
        try:
            self._parts_delivery_do(d)
        except Exception:
            L.log.exception("delivery report %r", d)    # never let a report take the window down

    def _parts_delivery_do(self, d):
        fid, k, n = d['part']
        pf = getattr(self, '_parts_file', None)
        if pf is None or pf['fid'] != fid:
            L.log.info("FILE-PART %d/%d (id %s): delivery report after the file was stopped or finished - ignored",
                       k, n, fid)
            return
        pf['idle_t'] = time.time()
        dest = d['dest']
        if (k, dest) in pf['wait']:                      # a part sent again to one node
            pf['wait'].discard((k, dest))
            pf['repair'][(k, dest)] = bool(d['delivered'])
        elif dest == L.BROADCAST and k in pf['wait']:
            pf['wait'].discard(k)
            if d['ok'] is None and d.get('n_all') is None:
                return                                  # the part did not even reach the hub: the red line stops it
            self._parts_broadcast_report(pf, k, n, d)
        else:
            return
        if not self._parts_busy:
            self._parts_next()                         # waiting after the last part: go on (or finish)

    def _parts_broadcast_report(self, pf, k, n, d):
        other = "other " if d.get('other') else ""
        if d['ok'] is None:                            # a v37 hub: only the numbers are known
            if (d.get('n_ok') or 0) < (d.get('n_all') or 0):
                self.chat_display.append("<span style='color:orange;'><i>Part %d of %d of %s reached %d of %d %snodes."
                                         "</i></span>" % (k, n, esc(pf['name']), d['n_ok'], d['n_all'], other))
            else:
                self.chat_display.append("<span style='color:green;'><i>✓ Part %d of %d delivered to %d of %d %s"
                                         "node(s)</i></span>" % (k, n, d.get('n_ok') or 0, d.get('n_all') or 0, other))
            return
        got = pf.setdefault('got', {})
        nodes = pf.setdefault('nodes', set())
        got[k] = set(d['ok'])
        nodes.update(d['ok'], d['missed'] or [])
        new = {}
        for j in sorted(got):
            for m in sorted(nodes - got[j]):
                if (j, m) not in pf['repair']:
                    pf['repair'][(j, m)] = None
                    new.setdefault(m, []).append(j)
                    self._parts_q.append({'path': pf['path'], 'name': pf['name'], 'k': j, 'n': n, 'fid': pf['fid'],
                                          'dest': m, 'dest_str': L.node_name(m), 'urgent': pf['urgent'],
                                          'repair': True})
        missed_k = sorted(m for m in nodes if m not in got[k])
        L.log.info("FILE-PART %d/%d of '%s' (id %s): broadcast reached %s%s", k, n, pf['name'], pf['fid'],
                   ",".join(L.node_name(m) for m in sorted(got[k])) or "no node",
                   ("; to send again: %s" % ", ".join("part%s %s to %s" % ("s" if len(js) > 1 else "",
                                                                          ",".join(map(str, js)), L.node_name(m))
                                                        for m, js in sorted(new.items()))) if new else "")
        if missed_k:
            self.chat_display.append("<span style='color:orange;'><i>Part %d of %d of %s did not reach %s - it will be "
                                     "sent again after the last part.</i></span>"
                                     % (k, n, esc(pf['name']), L.names_text(missed_k)))
        else:
            self.chat_display.append("<span style='color:green;'><i>✓ Part %d of %d delivered to %d of %d %snode(s)"
                                     "</i></span>" % (k, n, len(got[k]), len(nodes), other))
        for m, js in sorted(new.items()):
            js = [j for j in js if j != k]
            if js:                                     # a node that was offline when earlier parts were sent
                self.chat_display.append("<span style='color:orange;'><i>%s will also get part%s %s of %s after the "
                                         "last part.</i></span>" % (L.names_text([m]), "s" if len(js) > 1 else "",
                                                                    ", ".join(map(str, js)), esc(pf['name'])))

    def _parts_stop(self, resume_k, why):
        """Stop sending the rest of the big file; the same file to the same destination continues at resume_k."""
        pf = getattr(self, '_parts_file', None)
        if pf is None:
            return
        resume_k = max(1, min(resume_k, pf['n']))
        if not hasattr(self, '_parts_resume'):
            self._parts_resume = {}
        self._parts_resume[pf['key']] = {'k': resume_k, 'fid': pf['fid']}
        self._parts_q = []
        self._parts_file = None
        self._parts_busy = False
        L.log.warning("FILE-PARTS '%s' (id %s) stopped at part %d of %d (%s); can continue from part %d",
                      pf['name'], pf['fid'], pf['k'], pf['n'], why, resume_k)
        self.chat_display.append("<span style='color:red;'><i>✗ %s: sending stopped (%s). Send the same file to "
                                 "%s again to continue from part %d of %d.</i></span>"
                                 % (esc(pf['name']), esc(why), esc(pf['dest_str']), resume_k, pf['n']))

    def _parts_watch(self, msg):
        """A transfer failed while a big file is being sent: stop instead of sending the remaining parts into a link
        that does not work (the receiver could not complete the file anyway)."""
        pf = getattr(self, '_parts_file', None)
        if pf is None or "\u2717" not in msg or pf.get('repairing'):
            return                  # (v38) a part sent again to one node: its failure is reported at the end
        if "Could not reach the hub" in msg or "Delivery to Node" in msg:
            self._parts_stop(pf['k'], "part %d could not be delivered" % pf['k'])
        elif "did not receive the message" in msg:
            # the hub had a part but could not forward it: that is the part before the one being sent, or this one
            self._parts_stop(pf['k'] - 1, "the hub could not forward a part")

    def _part_worker(self, job):
        try:
            with open(job['path'], "rb") as f:
                f.seek((job['k'] - 1) * PART_RAW)
                data = f.read(PART_RAW)
            pname = "~P%s_%03dof%03d~%s" % (job['fid'], job['k'], job['n'], job['name'])
            body, info = L.pack_file(pname, data)
            info['name'] = "%s (part %d of %d)" % (job['name'], job['k'], job['n'])
            job.update(ok=True, body=body, info=info, part=True)
            L.log.info("FILE-PART %d/%d of '%s' (id %s): %d bytes -> %d bytes to send", job['k'], job['n'],
                       job['name'], job['fid'], len(data), len(body))
        except Exception as e:
            L.log.exception("preparing part %s of %s", job.get('k'), job.get('path'))
            job.update(ok=False, error="%s: %s" % (type(e).__name__, e))
        self.sig.prepared.emit(job)

    def cancel_transfers(self):
        r = QMessageBox.question(self, "Cancel transfers?", "Stop all files, pictures and sounds you are sending "
                                 "right now?\n(Short chat messages are not affected.)",
                                 QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if r == QMessageBox.Yes:
            pf = getattr(self, '_parts_file', None)
            if pf is not None:
                self.chat_display.append("<i>%s: %d part(s) not sent.</i>" % (esc(pf['name']), len(self._parts_q)))
                L.log.info("FILE-PARTS '%s' (id %s) cancelled at part %d of %d", pf['name'], pf['fid'], pf['k'],
                           pf['n'])
                self._parts_q = []
                self._parts_file = None
                self._parts_busy = False
            self.link.submit('cancel')

    def open_link(self, url):
        try:
            QDesktopServices.openUrl(url)
        except Exception:
            L.log.exception("opening %s", url)

    # ---------------------------------------------------------------- display
    def update_bar(self, label, pct):
        if pct >= 100 or not label:
            self.rx_bar.setVisible(False)
            return
        self.rx_bar.setFormat(label)
        self.rx_bar.setValue(pct)
        self.rx_bar.setVisible(True)

    def _who(self, src, broadcast, urgent):
        tag = " (broadcast)" if broadcast else ""
        u = " <span style='color:red;'><b>[URGENT]</b></span>" if urgent else ""
        if urgent:
            try:
                QApplication.alert(self)
                QApplication.beep()
            except Exception:
                pass
        return now_tag() + "<b style='color:#2e7d32;'>[%s]%s:</b>%s" % (esc(self.label(src)), tag, u)

    def display_text(self, src, text, broadcast, urgent=False):
        self.chat_display.append("%s %s" % (self._who(src, broadcast, urgent), esc(text)))

    def render_media(self, src, media_type, payload, broadcast, urgent=False):
        src_str = L.node_name(src)
        who = self._who(src, broadcast, urgent)
        if media_type == 'IMG':
            img = QImage.fromData(payload)
            if img.isNull():
                self.chat_display.append("%s <i>[an image that could not be decoded]</i>" % who)
                return
            ba = QByteArray()
            buf = QBuffer(ba)
            buf.open(QIODevice.WriteOnly)
            img.save(buf, "JPG")
            b64 = base64.b64encode(ba.data()).decode('ascii')
            self.chat_display.append("<b>[%s Image]:</b>%s<br><img src='data:image/jpeg;base64,%s' width='350'>"
                                     % (esc(self.label(src)), who.split("</b>", 1)[1], b64))
        elif media_type == 'AUD':
            try:
                d = received_dir()
                path = open_new(os.path.join(d, "%s_audio_from_%s.wav" % (time.strftime("%Y%m%d_%H%M%S"),
                                                                          L.safe_file_name(src_str.split()[0]))),
                                payload)
            except OSError as e:
                self.chat_display.append("<span style='color:red;'><i>Could not save the sound from %s: %s</i></span>"
                                         % (src_str, esc(e)))
                return
            self.player.setMedia(QMediaContent(QUrl.fromLocalFile(path)))
            self.player.play()
            self.chat_display.append("%s <i>[\U0001F3B5 Playing Audio]</i> <a href=%s>saved</a>"
                                     % (who, href(path)))

    def on_file(self, src, body, broadcast, urgent):
        threading.Thread(target=self._save_worker, args=(src, body, broadcast, urgent), name="save-file",
                         daemon=True).start()

    def _save_worker(self, src, body, broadcast, urgent):
        """Worker thread: check (size, SHA-256), decompress and save a received file."""
        src_str = L.node_name(src)
        try:
            name, data, info = L.unpack_file(body)
            d = received_dir()
            m = PART_RE.match(name)
            if m:                                   # (v37) one part of a big file
                self._save_part(src, src_str, m, data, info, broadcast, urgent, d)
                return
            base = "%s_from_%s_%s" % (time.strftime("%Y%m%d_%H%M%S"), L.safe_file_name(src_str.split()[0]), name)
            if not info['ok']:
                base += ".CORRUPT"
            path = open_new(os.path.join(d, base), data)        # (v33) short enough for Windows, never overwrites
            L.log.info("FILE-SAVED '%s' from %s: %d bytes%s, sha256 %s %s -> %s", name, src_str, len(data),
                       " (was LZMA)" if info['lzma'] else "", info['sha'][:16],
                       "OK" if info['ok'] else "MISMATCH (expected %d bytes, got %d)" % (info['size'], info['got']),
                       path)
            note = L.fmt_bytes(len(data)) + ("" if info['ok'] else " - CHECKSUM WRONG, the file is damaged")
            self.sig.file_saved.emit(src, name, path, bool(info['ok']), bool(broadcast), bool(urgent), note)
        except Exception as e:
            L.log.exception("saving a file from %s", src_str)
            self.sig.sys_msg.emit("<span style='color:red;'><i>✗ A file from %s could not be saved: %s</i></span>"
                                  % (src_str, esc(e)))

    def _save_part(self, src, src_str, m, data, info, broadcast, urgent, d):
        """(v37) keep a part in received/parts_<id>; when all are there, join them, check the SHA-256 of the whole
        file (its first 12 hex digits are the id) and save it like any received file."""
        fid, k, n, name = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4) or "file"
        who = L.safe_file_name(src_str.split()[0])
        pd = os.path.join(d, "parts_%s_%s" % (who, fid))
        done = self.__dict__.setdefault('_parts_done', set())   # (v38) files put together here: (folder, sender, id)
        with _parts_lock:
            if (d, who, fid) in done:
                # (v38) the sender did not hear that this node had the part, and sent it again
                L.log.info("FILE-PART %d/%d of '%s' from %s: the file is already complete here - ignored", k, n,
                           name, src_str)
                return
            os.makedirs(pd, exist_ok=True)
            if not info['ok']:
                L.log.warning("FILE-PART %d/%d of '%s' from %s: checksum wrong - not kept", k, n, name, src_str)
                self.sig.sys_msg.emit("<span style='color:red;'><i>✗ Part %d of %d of %s from %s arrived damaged.</i>"
                                      "</span>" % (k, n, esc(name), esc(src_str)))
                return
            with open(os.path.join(pd, "%03d.part" % k), "wb") as f:
                f.write(data)
            have = sorted(x for x in os.listdir(pd) if x.endswith(".part"))
            L.log.info("FILE-PART %d/%d of '%s' from %s received (%d of %d here)", k, n, name, src_str, len(have), n)
            if len(have) < n:
                self.sig.sys_msg.emit("<i>\U0001F4C1 %s from %s: part %d of %d received (%d of %d here).</i>"
                                      % (esc(name), esc(src_str), k, n, len(have), n))
                return
            h = hashlib.sha256()
            chunks = []
            for i in range(1, n + 1):
                with open(os.path.join(pd, "%03d.part" % i), "rb") as f:
                    c = f.read()
                h.update(c)
                chunks.append(c)
            whole = b"".join(chunks)
            ok = h.hexdigest()[:12] == fid
            base = "%s_from_%s_%s" % (time.strftime("%Y%m%d_%H%M%S"), L.safe_file_name(src_str.split()[0]), name)
            if not ok:
                base += ".CORRUPT"
            path = open_new(os.path.join(d, base), whole)
            if ok:
                done.add((d, who, fid))
            for x in os.listdir(pd):
                try:
                    os.remove(os.path.join(pd, x))
                except OSError:
                    pass
            try:
                os.rmdir(pd)
            except OSError:
                pass
        L.log.info("FILE-SAVED '%s' from %s: %d bytes from %d parts, sha256 %s -> %s", name, src_str, len(whole), n,
                   "OK" if ok else "MISMATCH", path)
        note = "%s, %d parts" % (L.fmt_bytes(len(whole)), n) + ("" if ok else " - CHECKSUM WRONG, the file is damaged")
        self.sig.file_saved.emit(src, name, path, bool(ok), bool(broadcast), bool(urgent), note)

    def show_file(self, src, name, path, ok, broadcast, urgent, note):
        color = "" if ok else " style='color:red;'"
        self.chat_display.append("%s <span%s>\U0001F4C1 <b>%s</b> (%s)</span> - <a href=%s>open</a> | "
                                 "<a href=%s>folder</a>"
                                 % (self._who(src, broadcast, urgent), color, esc(name), esc(note), href(path),
                                    href(os.path.dirname(path))))

    def closeEvent(self, event):
        self.link.stop()
        super().closeEvent(event)
