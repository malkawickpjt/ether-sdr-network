"""Tiny PyQt5 stand-in: signals queue to the GUI (main) thread like real Qt AutoConnection."""
import queue
import threading

_events = queue.Queue()

def _post(fn, args):
    _events.put((fn, args))

def process_events(timeout=0.0):
    """Run queued slot calls in the calling (GUI) thread."""
    n = 0
    try:
        fn, args = _events.get(timeout=timeout)
        fn(*args); n += 1
        while True:
            fn, args = _events.get_nowait()
            fn(*args); n += 1
    except queue.Empty:
        pass
    return n

_TYPES = {int: (int,), str: (str,), bytes: (bytes,), bool: (bool,), list: (list,), float: (float, int),
          object: (object,)}

class BoundSignal:
    def __init__(self, types=()):
        self.types = types
        self.slots = []
    def connect(self, slot):
        self.slots.append(slot)
    def emit(self, *args):
        if self.types:
            if len(args) != len(self.types):
                raise TypeError("signal expects %d args, got %d" % (len(self.types), len(args)))
            for a, t in zip(args, self.types):
                if not isinstance(a, _TYPES.get(t, (t,))):
                    raise TypeError("signal arg %r is not %s" % (a, t))
        for s in self.slots:
            if threading.current_thread() is threading.main_thread():
                s(*args)
            else:
                _post(s, args)

class pyqtSignal:
    def __init__(self, *types):
        self.types = types
    def __set_name__(self, owner, name):
        self.name = name
    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        key = '_sig_' + self.name
        if key not in obj.__dict__:
            obj.__dict__[key] = BoundSignal(self.types)
        return obj.__dict__[key]

class QObject:
    def __init__(self, *a, **k):
        pass

class QTimer:
    def __init__(self, *a):
        self.timeout = BoundSignal()
        self._run = False
    def start(self, ms):
        self._run = True
        def loop():
            import time
            while self._run:
                time.sleep(ms / 1000.0)
                for s in self.timeout.slots:
                    _post(s, ())
        threading.Thread(target=loop, daemon=True).start()
    def stop(self):
        self._run = False
    @staticmethod
    def singleShot(ms, fn):
        t = threading.Timer(ms / 1000.0, lambda: _post(fn, ()))
        t.daemon = True
        t.start()

class Qt:
    KeepAspectRatio = 1

class QIODevice:
    WriteOnly = 2

class QByteArray:
    def __init__(self, b=b""):
        self.b = bytearray(b)
    def data(self):
        return bytes(self.b)
    def __bytes__(self):
        return bytes(self.b)

class QBuffer:
    def __init__(self, ba):
        self.ba = ba
    def open(self, mode):
        return True

class QUrl:
    def __init__(self, s=""):
        self.s = s
    @staticmethod
    def fromLocalFile(p):
        p = p.replace("\\", "/")
        return QUrl("file://" + ("" if p.startswith("/") else "/") + p)
    def toString(self):
        return self.s
    def toLocalFile(self):
        return self.s[7:] if self.s.startswith("file://") else ""
