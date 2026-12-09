"""
rt_compat.py - (v34) lets the real-time tests (rt_test.py, rt_adaptive.py, rt_autogain.py, rt_failover.py) run either

  * with the small in-process stand-ins for PyQt5 and pyzmq in fakes/ (default; runs anywhere), or
  * with the REAL PyQt5 and pyzmq (set RT_REAL=1) - the libraries the lab PCs use.  On Linux without a display the
    windows are drawn off-screen; on Windows they appear for the duration of the test.

    python rt_failover.py                 (stand-ins)
    set RT_REAL=1 & python rt_failover.py (Windows, real libraries)
    RT_REAL=1 python3 rt_failover.py      (Linux, real libraries)

Only the parts of Qt that need a person are replaced in the real mode: the file dialog returns
QFileDialog.next_path, QMessageBox.question returns the next of QMessageBox.answers (default Yes), and every line
appended to a chat window is also kept in chat_display.lines.  If QtMultimedia cannot be loaded (Linux without
PulseAudio), a stand-in is used for it (the tests play no sound).

The tests read widget state through visible(), text(), title(), fmt() and label() below, which work in both modes.
"""
import os
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
REAL = os.environ.get('RT_REAL', '') == '1'
os.environ.setdefault('ETHER_SYS_IN_CHAT', '1')   # (v39) the tests read system lines from the chat, as in v38

if not REAL:
    sys.path.insert(0, os.path.join(HERE, "fakes"))
    from PyQt5.QtCore import process_events            # noqa: F401  (the stand-in's event pump)
    from PyQt5.QtWidgets import QFileDialog, QMessageBox  # noqa: F401
    app = None
    MODE = "stand-ins for PyQt5 and pyzmq (fakes/)"
else:
    if sys.platform.startswith('linux') and not os.environ.get('DISPLAY'):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    try:
        import PyQt5.QtMultimedia  # noqa: F401
    except ImportError:
        # (only on a Linux test machine without PulseAudio: the tests do not play sound)
        mm = types.ModuleType('PyQt5.QtMultimedia')

        class _Stub:
            def __init__(self, *a, **k):
                pass

            def __getattr__(self, name):
                return lambda *a, **k: None
        mm.QMediaContent = mm.QMediaPlayer = _Stub
        sys.modules['PyQt5.QtMultimedia'] = mm
    from PyQt5.QtCore import PYQT_VERSION_STR, QT_VERSION_STR
    from PyQt5.QtWidgets import QApplication, QFileDialog, QMessageBox, QTextBrowser
    import zmq
    app = QApplication.instance() or QApplication([sys.argv[0]])
    MODE = "REAL PyQt5 %s (Qt %s), pyzmq %s (libzmq %s), Python %s" % (
        PYQT_VERSION_STR, QT_VERSION_STR, zmq.__version__, zmq.zmq_version(), sys.version.split()[0])

    _orig_append = QTextBrowser.append

    def _append(self, html):
        self.__dict__.setdefault('lines', []).append(html)
        _orig_append(self, html)
    QTextBrowser.append = _append
    QTextBrowser.lines = property(lambda self: self.__dict__.setdefault('lines', []))

    QApplication.alerts = 0                          # chat_ui flashes the window for urgent messages: count it
    _orig_alert = QApplication.alert

    def _alert(*a, **k):
        QApplication.alerts += 1
        return _orig_alert(*a, **k)
    QApplication.alert = staticmethod(_alert)

    QFileDialog.next_path = ""
    QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: (QFileDialog.next_path, ""))
    QMessageBox.answers = []
    QMessageBox.asked = []

    def _question(parent, title, text, *a, **k):
        QMessageBox.asked.append((title, text))
        return QMessageBox.answers.pop(0) if QMessageBox.answers else QMessageBox.Yes
    QMessageBox.question = staticmethod(_question)
    for _n in ('information', 'warning', 'critical'):
        setattr(QMessageBox, _n, staticmethod(lambda *a, **k: QMessageBox.Ok))

    from PyQt5.QtGui import QDesktopServices
    QDesktopServices.opened = []                      # links the user clicks are recorded, not opened

    def _open(url):
        QDesktopServices.opened.append(url)
        return True
    QDesktopServices.openUrl = staticmethod(_open)

    def process_events(timeout=0.0):
        """run Qt's event loop for `timeout` seconds (signals from the protocol threads arrive here)"""
        end = time.time() + timeout
        while True:
            app.processEvents()
            if time.time() >= end:
                return
            time.sleep(0.005)

print("[rt] %s" % MODE, flush=True)


def visible(w):
    return (not w.isHidden()) if REAL else w.visible


def text(w):
    return w.text() if REAL else w.text


def title(w):
    return w.windowTitle() if REAL else getattr(w, 'title', '')


def fmt(bar):
    return bar.format() if REAL else bar.fmt


def label(lbl):
    return lbl.text() if REAL else lbl.t


def test_image(path, nbytes, seed=1):
    """Write a test picture to `path` and return what the tests compare the received picture with.  Stand-ins:
    random bytes behind a JPEG header (the stand-in QImage passes bytes through unchanged).  Real Qt: a real JPEG
    (shapes in random colours) - the window scales and re-encodes it, so only its size can be compared."""
    import random
    r = random.Random(seed)
    if not REAL:
        data = b"\xff\xd8\xff\xe0" + bytes(r.getrandbits(8) for _ in range(nbytes - 4))
        with open(path, "wb") as f:
            f.write(data)
        return data
    from PyQt5.QtCore import Qt, QRect
    from PyQt5.QtGui import QImage, QPainter, QColor
    img = QImage(640, 480, QImage.Format_RGB32)       # (the window scales pictures to fit 640 x 640)
    img.fill(QColor(r.randrange(256), r.randrange(256), r.randrange(256)))
    p = QPainter(img)
    for _ in range(max(10, nbytes // 400)):
        p.setBrush(QColor(r.randrange(256), r.randrange(256), r.randrange(256)))
        p.drawEllipse(QRect(r.randrange(640), r.randrange(480), r.randrange(10, 120), r.randrange(10, 120)))
    p.end()
    img.save(path, "JPG", 90)
    return (img.width(), img.height())


def image_matches(received, sent):
    """did the picture in a chat line (its bytes) arrive as the test picture?"""
    if not REAL:
        return received == sent
    from PyQt5.QtGui import QImage
    q = QImage.fromData(received)
    return not q.isNull() and (q.width(), q.height()) == sent
