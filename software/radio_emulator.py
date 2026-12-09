"""
radio_emulator.py - stand-in for the GNU Radio flowgraphs + SDRs, so the hub and the nodes can be
run on ONE PC without radios (useful for testing protocol/UI changes).

For every node it binds the two ZMQ sockets the flowgraph would bind (PULL for bytes to transmit,
PUB for received bytes) and simulates the FDD air interface in real time with the same channel
model as netsim.py: 48 ms frames, Pluto buffer timing, uplink collisions, random loss,
burst-acquisition loss and RX latency.

    python radio_emulator.py --loss 0.02
    python hub.py
    python file_whatsappRING3.py --node A --tx tcp://127.0.0.1:6555 --rx tcp://127.0.0.1:6556
    python file_whatsappRING3.py --node B --tx tcp://127.0.0.1:7555 --rx tcp://127.0.0.1:7556

Default ports: hub 5555/5556, A 6555/6556, B 7555/7556, C 8555/8556, D 9555/9556.
Use the same --samp-rate here and in the apps.

Automatic gain (hub.py --auto-gain) can be tried too: --levels gives each node's signal strength at
the hub (dB at hub gain 0), and the emulator then also provides the hub flowgraph's level output
(port 5557) and XML-RPC gain control (port 18080), with the hub's RX gain in manual mode:

    python radio_emulator.py --levels A:-62,B:-50
    python hub.py --auto-gain
"""

import argparse
import collections
import heapq
import random
import threading
import time
from array import array
from xmlrpc.server import SimpleXMLRPCServer

import netsim as N
import sdr_link as L


class RealTimeSim:
    """Same interface as netsim.Sim but driven by the wall clock (time.perf_counter)."""

    def __init__(self):
        self.q = []
        self.n = 0
        self.lock = threading.Lock()

    @property
    def t(self):
        return time.perf_counter()

    def at(self, t, fn, *a):
        with self.lock:
            heapq.heappush(self.q, (t, self.n, fn, a))
            self.n += 1

    def run_due(self):
        while True:
            with self.lock:
                if not self.q or self.q[0][0] > time.perf_counter():
                    return
                _t, _n, fn, a = heapq.heappop(self.q)
            fn(*a)

    def next_time(self):
        with self.lock:
            return self.q[0][0] if self.q else None


class Port:
    """One emulated flowgraph: PULL (what the app transmits) + PUB (what the app receives)."""

    def __init__(self, zmq, ctx, sim, ch, phy, name, nid, tx_addr, rx_addr):
        self.zmq = zmq
        self.name = name
        self.nid = nid
        self.alive = True
        self.phy = phy
        self.pull = ctx.socket(zmq.PULL)
        self.pull.bind(tx_addr)
        self.pub = ctx.socket(zmq.PUB)
        self.pub.bind(rx_addr)
        self.role = 'hub' if nid == L.HUB_ID else 'node'    # (v34) which frequencies this flowgraph uses
        self.radio = N.TxRadio(sim, phy, name, ch, uplink=(self.role == 'node'))
        self.rx_phase = random.random() * phy.rx_buf_s
        self.rx_frames = 0
        # (v27) the flowgraph's rate and whether it runs (netsim.Channel checks both)
        self.sim = sim
        self.ch = ch
        self.fg_rate = (int(phy.samp_rate), phy.bits_per_symbol)       # (v29) mode
        self.fg_up = True
        self.fg_since = 0.0
        self.fg_gen = 0
        self.switches = []
        self.txbuf = bytearray()                     # (v38 protocol 8) bytes of a packet not complete yet

    def switch(self, rate, restart_s=2.0):
        """(v27) what run_station.py does for a RATE-SWITCH: stop this flowgraph, start one at `rate`."""
        self.fg_gen += 1
        g = self.fg_gen
        t = time.perf_counter()
        self.fg_up = False
        self.radio.dead_after = t
        self.switches.append((t, L.as_mode(rate)))
        self.sim.at(t + restart_s, self._fg_start, g, L.as_mode(rate))

    def switch_role(self, role, rate, restart_s=2.0):
        """(v34) what run_station.py does for a ROLE-SWITCH: stop this flowgraph, start one with the frequencies of
        `role` ('hub': TX 3.4 GHz / RX 1.8 GHz, 'node': the opposite) at `rate`."""
        self.fg_gen += 1
        g = self.fg_gen
        t = time.perf_counter()
        self.fg_up = False
        self.radio.dead_after = t
        self.switches.append((t, L.as_mode(rate)))
        self.roles = getattr(self, 'roles', []) + [(t, role)]
        self.sim.at(t + restart_s, self._fg_start, g, L.as_mode(rate), role)

    def kill(self):
        """(v34 tests) the station's PC is switched off: nothing is sent or received any more"""
        self.alive = False
        self.fg_gen += 1
        self.fg_up = False
        self.radio.dead_after = time.perf_counter()

    def revive(self, role):
        """(v34 tests) the station is started again (run_station.py starts its flowgraph in `role`)"""
        self.alive = True
        self.switch_role(role, self.fg_rate, 1.0)

    def _fg_start(self, g, rate, role=None):
        if g != self.fg_gen:
            return
        if role is not None:
            self.role = role
        p0 = self.phy
        self.phy = L.PhyParams(samp_rate=rate[0], sps=p0.sps, bits_per_symbol=rate[1], usrp_rate=p0.usrp_rate,
                               tx_buffer=p0.tx_buffer, rx_buffer=p0.rx_buffer)
        self.radio = N.TxRadio(self.sim, self.phy, self.name, self.ch, uplink=(self.role == 'node'))
        self.txbuf = bytearray()                     # (v38) a new flowgraph starts with an empty stream
        self.rx_dir = None                           # (v35) a new flowgraph runs with the launcher's frequencies
        if getattr(self, 'gain_server', None) is not None:
            self.gain_server.flowgraph_restarted()
        self.fg_rate = rate
        self.fg_up = True
        self.fg_since = time.perf_counter()

    def start_heartbeat(self, ctx, zmq, addr):
        """(v27) the level output every station's flowgraph has under run_station.py (noise only, no gain model):
        the app sees a flowgraph restart in it"""
        self.hb = ctx.socket(zmq.PUB)
        self.hb.bind(addr)
        self.sim.at(time.perf_counter() + self.phy.rx_buf_s, self._hb_tick)

    def _hb_tick(self):
        if self.fg_up:
            self.hb.send(array('f', [1e-4] * 8).tobytes())
        self.sim.at(time.perf_counter() + self.phy.rx_buf_s, self._hb_tick)

    def rx_deliver_time(self, te):
        # frames reach the app on Pluto RX-buffer boundaries, in order (same jitter for a whole buffer)
        k = int((te - self.rx_phase) / self.phy.rx_buf_s) + 1
        return self.rx_phase + k * self.phy.rx_buf_s + 0.004 + ((k * 2654435761) % 1000) / 1000.0 * 0.006

    def deliver(self, raw):
        if getattr(self, 'lvl_stop', False) or not self.fg_up or not self.alive:
            return                                   # test: a stalled flowgraph delivers nothing at all
        self.rx_frames += 1
        self.pub.send(raw)

    # ---- hub with manual gain: level output + XML-RPC control, like run_station.py --auto-gain adds
    def start_levels(self, sim, ch, zmq, ctx, addr):
        self.lvl = ctx.socket(zmq.PUB)
        self.lvl.bind(addr)
        self.lvl_rng = random.Random(7)
        sim.at(time.perf_counter() + self.phy.rx_buf_s, self._level_tick, sim, ch, time.perf_counter())

    def _level_tick(self, sim, ch, b0):
        if getattr(self, 'lvl_stop', False):
            return                                   # test: a stalled flowgraph
        if not self.fg_up or not self.alive:         # (v27) restarting at another rate: no level output meanwhile
            sim.at(b0 + 2 * self.phy.rx_buf_s, self._level_tick, sim, ch, b0 + self.phy.rx_buf_s)
            return
        b1 = b0 + self.phy.rx_buf_s
        # (v35) every station's receiver has its own gain (and, with a geometry, its own levels)
        vals = ch.level_samples(b0, b1, self.lvl_rng, None if self.nid == L.HUB_ID or self.name not in ch.rx_gain
                                else self.name)
        self.lvl.send(array('f', vals).tobytes())
        sim.at(b1 + self.phy.rx_buf_s, self._level_tick, sim, ch, b1)

    # ---- (v36) the pilot estimator run_station.py --pilot adds: one record per frame on its own PUB socket
    def start_pilot(self, ctx, zmq, addr):
        self.pilot_pub = ctx.socket(zmq.PUB)
        self.pilot_pub.bind(addr)

    def pilot_on(self):
        return getattr(self, 'pilot_pub', None) is not None and self.fg_up and self.alive

    def deliver_pilot(self, rec):
        if getattr(self, 'lvl_stop', False):
            return                                   # test: a stalled flowgraph delivers nothing
        self.pilot_pub.send(rec)

    def freq_applied(self, name, value):
        """(v35) the flowgraph's control changed a frequency (a listening turn): which direction this port hears,
        whether anyone hears its TX"""
        what, v = N.freq_dir(self.role, name, value)
        if what == 'rx':
            self.rx_dir = v
        else:
            self.radio.parked = v


class GainServer:
    """The hub flowgraph's gain control (XML-RPC), as run_station.py --auto-gain adds it."""

    def __init__(self, ch, port, gain, mode='fast_attack'):
        self.ch = ch
        self.rx_gain = gain
        self.mode = mode
        self.initial = (gain, mode)
        self.calls = 0
        ch.gain_hist = [(0.0, int(round(gain)))]
        ch.mode_hist = [(0.0, mode)]
        self.srv = SimpleXMLRPCServer(('127.0.0.1', port), allow_none=True, logRequests=False)
        self.srv.register_instance(self)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def flowgraph_restarted(self):
        """(v34 model) a new flowgraph process starts with its own gain settings (the Pluto's AGC)"""
        self.rx_gain, self.mode = self.initial
        t = time.perf_counter()
        self.ch.gain_hist.append((t, int(round(self.rx_gain))))
        self.ch.mode_hist.append((t, self.mode))

    def get_rx_gain(self):
        return self.rx_gain

    def set_rx_gain(self, v):
        self.rx_gain = v
        self.calls += 1
        self.ch.gain_hist.append((time.perf_counter(), int(round(v))))

    def get_rx_gain_mode(self):
        return self.mode

    def set_rx_gain_mode(self, m):
        self.mode = m
        self.ch.mode_hist.append((time.perf_counter(), m))


class StationControl:
    """(v35) one station's flowgraph control (XML-RPC), as run_station.py adds it to every copy with --failover:
    RX gain + gain mode and (v35, freqs=True) RX / TX frequency.  Its receiver: hub E's is the channel's gain_hist /
    mode_hist, a node's is ch.rx_gain[name]."""

    def __init__(self, port, ch, srv_port, gain=50, mode='fast_attack', freqs=True):
        self.port = port
        self.ch = ch
        self.freqs = freqs
        self.initial = (float(gain), mode)
        self.rx_gain, self.mode = float(gain), mode
        self.calls = collections.Counter()
        if port.nid != L.HUB_ID:
            ch.rx_gain[port.name] = [[(0.0, int(round(gain)))], [(0.0, mode)]]
        else:
            ch.gain_hist = [(0.0, int(round(gain)))]
            ch.mode_hist = [(0.0, mode)]
        self.rx_freq, self.tx_freq = self._role_freqs()
        self.srv = SimpleXMLRPCServer(('127.0.0.1', srv_port), allow_none=True, logRequests=False)
        self.srv.register_instance(self)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def _role_freqs(self):
        return (float(N.UL_HZ), float(N.DL_HZ)) if self.port.role == 'hub' else (float(N.DL_HZ), float(N.UL_HZ))

    def _hists(self):
        return (self.ch.gain_hist, self.ch.mode_hist) if self.port.nid == L.HUB_ID else self.ch.rx_gain[self.port.name]

    def _dispatch(self, method, params):
        self.calls[method] += 1
        if method.endswith('_freq') and not self.freqs:
            raise Exception('method "%s" is not supported' % method)    # a copy made by an older run_station.py
        return getattr(self, method)(*params)

    def flowgraph_restarted(self):
        """a new flowgraph process: its own gain settings (the Pluto's AGC) and the launcher's frequencies"""
        self.rx_gain, self.mode = self.initial
        t = time.perf_counter()
        g, m = self._hists()
        g.append((t, int(round(self.rx_gain))))
        m.append((t, self.mode))
        self.rx_freq, self.tx_freq = self._role_freqs()

    def get_rx_gain(self):
        return self.rx_gain

    def set_rx_gain(self, v):
        self.rx_gain = float(v)
        self._hists()[0].append((time.perf_counter(), int(round(v))))
        return True

    def get_rx_gain_mode(self):
        return self.mode

    def set_rx_gain_mode(self, m):
        self.mode = m
        self._hists()[1].append((time.perf_counter(), m))
        return True

    def get_rx_freq(self):
        return self.rx_freq

    def set_rx_freq(self, v):
        self.rx_freq = float(v)
        self.port.freq_applied('rx_freq', self.rx_freq)
        return True

    def get_tx_freq(self):
        return self.tx_freq

    def set_tx_freq(self, v):
        self.tx_freq = float(v)
        self.port.freq_applied('tx_freq', self.tx_freq)
        return True


def parse_nodes(specs):
    out = []
    for spec in specs:
        name, tx_port, rx_port = spec.split(':')
        nid = L.HUB_ID if name in ('E', 'HUB', 'hub') else L.NODE_MAP[name]
        out.append((name, nid, "tcp://127.0.0.1:%s" % tx_port, "tcp://127.0.0.1:%s" % rx_port))
    return out


DEFAULT_NODES = ["E:5555:5556", "A:6555:6556", "B:7555:7556", "C:8555:8556", "D:9555:9556"]


class Emulator:
    def __init__(self, nodes, loss=0.02, loss_ul=None, phy=None, zmq_module=None, seed=None, acq=(0.3, 0.05),
                 levels=None, level_addr=L.LEVEL_ADDR, ctl_port=18080, start_gain=50, geometry=None, controls=None,
                 freqs=True, pilot=None):
        """(v35) geometry: station name -> (x, y) metres (netsim.set_geometry: every pair its own level and margin);
        controls: station name -> (XML-RPC port, level output address) - every such station gets its own flowgraph
        control (gain + frequency, StationControl) and level output, as run_station.py --failover gives every PC.
        (v36) pilot: station name -> PUB address of its flowgraph's pilot estimator (run_station.py --pilot); the
        SNR follows the channel's margin model (netsim.Channel.pilot_snr)"""
        if zmq_module is None:
            import zmq as zmq_module
        self.zmq = zmq_module
        self.phy = phy or L.PhyParams()
        self.sim = RealTimeSim()
        self.ch = N.Channel(self.sim, random.Random(seed), loss, loss if loss_ul is None else loss_ul, acq)
        self.ctx = self.zmq.Context()
        self.ports = []
        for name, nid, tx, rx in nodes:
            p = Port(self.zmq, self.ctx, self.sim, self.ch, self.phy, name, nid, tx, rx)
            self.ports.append(p)
            if nid == L.HUB_ID:
                self.ch.hub = p
            else:
                self.ch.nodes[name] = p
            self.ch.hosts.append(p)                 # (v34) frames go to the ports whose role listens on that direction
        self.running = False
        self.gr_backlog_s = 60.0      # ~1250 frames of GNU Radio buffering before back-pressure
        self.gain = None
        if levels:
            self.ch.manual = True
            self.ch.path0 = dict(levels)
            for p in self.ports:
                if p.nid != L.HUB_ID:
                    self.ch.atten_hist[p.name] = [(0.0, 0)]
            self.gain = GainServer(self.ch, ctl_port, start_gain)
            self.ch.hub.gain_server = self.gain          # (v34) reset to the defaults when its flowgraph restarts
            self.ch.hub.start_levels(self.sim, self.ch, self.zmq, self.ctx, level_addr)
        if pilot:
            self.ch.pilot = True
            self.ch.pilot_rng = random.Random(4242 if seed is None else seed + 4242)
            for p in self.ports:
                if p.name in pilot:
                    p.start_pilot(self.ctx, self.zmq, pilot[p.name])
        self.controls = {}
        if geometry is not None:
            self.ch.manual = True
            N.set_geometry(self.ch, geometry)
            for p in self.ports:
                if p.nid != L.HUB_ID:
                    self.ch.atten_hist[p.name] = [(0.0, 5)]
            for p in self.ports:
                if controls and p.name in controls:
                    srv_port, lvl_addr = controls[p.name]
                    c = StationControl(p, self.ch, srv_port, start_gain, freqs=freqs)
                    self.controls[p.name] = c
                    p.gain_server = c
                    p.start_levels(self.sim, self.ch, self.zmq, self.ctx, lvl_addr)

    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self.run, name="emulator", daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False

    def run(self):
        zmq = self.zmq
        poller = zmq.Poller()
        for p in self.ports:
            poller.register(p.pull, zmq.POLLIN)
        by_sock = {p.pull: p for p in self.ports}
        while self.running:
            nt = self.sim.next_time()
            timeout = 10 if nt is None else max(0, min(10, int((nt - time.perf_counter()) * 1000)))
            ready = poller.poll(timeout)
            stalled = 0
            for sock, _ev in ready:
                p = by_sock[sock]
                if p.radio.hw_end - time.perf_counter() >= self.gr_backlog_s:
                    stalled += 1              # GNU Radio buffers full: stop reading (back-pressure)
                    continue
                while p.radio.hw_end - time.perf_counter() < self.gr_backlog_s:
                    try:
                        data = sock.recv(zmq.NOBLOCK)
                    except zmq.Again:
                        break
                    if not (p.fg_up and p.alive):            # (v27) nothing is sent while the flowgraph restarts
                        continue
                    # (v38 protocol 8) the flowgraph's stream_to_tagged_stream cuts the byte stream into packets of
                    # its packet length (60, or 204 at the packed QPSK modes): a partial packet waits for the rest
                    p.txbuf += data
                    n = len(p.txbuf) - len(p.txbuf) % p.phy.pkt_len
                    if n:
                        p.radio.push(bytes(p.txbuf[:n]), time.perf_counter())
                        del p.txbuf[:n]
            if ready and stalled == len(ready):
                time.sleep(0.005)
            self.sim.run_due()

    def stats(self):
        return dict(self.ch.st)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--nodes', nargs='+', default=DEFAULT_NODES, help="NAME:TXPORT:RXPORT (E = hub)")
    ap.add_argument('--loss', type=float, default=0.02, help="random frame loss probability")
    ap.add_argument('--samp-rate', type=float, default=48000)
    ap.add_argument('--bps', type=int, default=1, choices=(1, 2), help="1 = BPSK, 2 = QPSK (v28)")
    ap.add_argument('--levels', default='',
                    help="e.g. A:-62,B:-50 - node levels at the hub (dB at gain 0): hub RX gain becomes manual, "
                         "with level output and XML-RPC control for hub.py --auto-gain")
    ap.add_argument('--no-packing', action='store_true',
                    help="(v38) like the apps' --no-packing: QPSK modes in 60-byte packets")
    a = ap.parse_args()
    if a.no_packing:
        L.PACKING = False
    phy = L.PhyParams(samp_rate=a.samp_rate, bits_per_symbol=a.bps)
    levels = {k: float(v) for k, v in (x.split(':') for x in a.levels.split(',') if x)}
    emu = Emulator(parse_nodes(a.nodes), loss=a.loss, phy=phy, levels=levels)
    if levels:
        print("Hub RX gain: manual, controlled on XML-RPC port 18080; level output on %s" % L.LEVEL_ADDR)
    emu.start()
    print("Emulating %d radios (%s, loss %.1f%%). Ctrl+C to stop." % (len(emu.ports), phy.describe(), a.loss * 100))
    for name, _nid, tx, rx in parse_nodes(a.nodes):
        print("  %-2s app --tx %s --rx %s" % (name, tx, rx))
    try:
        while True:
            time.sleep(10)
            print("  channel:", ", ".join("%s=%d" % kv for kv in sorted(emu.stats().items())) +
                  ("" if emu.gain is None else "  | hub RX gain %s dB" % emu.gain.rx_gain))
    except KeyboardInterrupt:
        emu.stop()


if __name__ == '__main__':
    main()
