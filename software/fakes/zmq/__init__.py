"""Minimal in-process stand-in for pyzmq (PUSH/PULL, PUB/SUB, Poller) - test use only."""
import collections
import threading
import time

PUB, SUB, PULL, PUSH = 1, 2, 7, 8
NOBLOCK = 1
POLLIN = 1
SNDHWM, RCVHWM, LINGER, IMMEDIATE, SUBSCRIBE = 23, 24, 17, 39, 6

class ZMQError(Exception):
    pass

class Again(ZMQError):
    pass

_cv = threading.Condition()
_bound = {}                                   # addr -> socket (PULL or PUB)
_subs = collections.defaultdict(list)         # addr -> [SUB sockets]

CURRENT_NS = None
HWM_TOTAL = 3000          # PUSH SNDHWM 2000 + flowgraph PULL default RCVHWM 1000

class Context:
    def __init__(self, *a):
        self.ns = CURRENT_NS
    def socket(self, kind):
        s = Socket(kind)
        s.ns = self.ns
        return s
    def term(self):
        pass

class Socket:
    def __init__(self, kind):
        self.ns = None
        self.kind = kind
        self.q = collections.deque()
        self.addr = None
        self.opts = {}
    def setsockopt(self, opt, val):
        self.opts[opt] = val
    def setsockopt_string(self, opt, val):
        self.opts[opt] = val
    def _key(self, addr):
        return ("%s|%s" % (self.ns, addr)) if self.ns else addr
    def bind(self, addr):
        addr = self._key(addr)
        with _cv:
            if addr in _bound:
                raise ZMQError("address in use " + addr)
            _bound[addr] = self
            self.addr = addr
    def connect(self, addr):
        addr = self._key(addr)
        self.addr = addr
        if self.kind == SUB:
            with _cv:
                _subs[addr].append(self)
    def disconnect(self, addr):
        addr = self._key(addr)
        with _cv:
            if self.kind == SUB:
                lst = _subs.get(addr, [])
                if self not in lst:
                    raise ZMQError("not connected to " + addr)
                lst.remove(self)
            elif self.addr != addr:
                raise ZMQError("not connected to " + addr)
            self.addr = None
    def send(self, data, flags=0):
        data = bytes(data)
        with _cv:
            if self.kind == PUSH:
                peer = _bound.get(self.addr)
                if peer is None:
                    raise Again()
                while len(peer.q) >= HWM_TOTAL:       # blocking send, like a full ZMQ pipe
                    if flags & NOBLOCK:
                        raise Again()
                    self.blocked = getattr(self, 'blocked', 0) + 1
                    _cv.wait(0.05)
                peer.q.append(data)
            elif self.kind == PUB:
                for s in _subs.get(self.addr, []):
                    s.q.append(data)
            _cv.notify_all()
    def recv(self, flags=0):
        with _cv:
            while not self.q:
                if flags & NOBLOCK:
                    raise Again()
                _cv.wait(0.05)
            return self.q.popleft()
    def close(self, linger=None):
        pass

class Poller:
    def __init__(self):
        self.socks = []
    def register(self, sock, ev=POLLIN):
        self.socks.append(sock)
    def poll(self, timeout=None):
        end = None if timeout is None else time.perf_counter() + timeout / 1000.0
        with _cv:
            while True:
                ready = [(s, POLLIN) for s in self.socks if s.q]
                if ready:
                    return ready
                if end is not None:
                    rem = end - time.perf_counter()
                    if rem <= 0:
                        return []
                    _cv.wait(min(rem, 0.01))
                else:
                    _cv.wait(0.01)
