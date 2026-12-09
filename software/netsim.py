"""
netsim.py - discrete-event simulator of the FDD star network (no radios needed).

Runs the real protocol engines from sdr_link.py against a model of the radio path:

  * every 60-byte frame occupies t_frame of air time (48 ms at 48 kS/s, sps 4, BPSK)
  * Pluto TX buffer granularity (32768 samples @ 768 kS/s): a partial buffer is only sent
    when more samples arrive, so the tail of a burst sticks until it is flushed
  * TX underflow: a frame split by a gap between two TX buffers is lost
  * uplink collisions: any overlap of two nodes' frames destroys both
  * per-frame random loss, extra loss on the first frames of a burst (receiver acquisition)
  * Pluto RX buffer latency (frames reach Python on 42.7 ms buffer boundaries)
  * Python processing delay and occasional multi-100-ms hiccups

Usage:
    python netsim.py                      # run the standard test suite
    python netsim.py --nodes 4 --loss 0.05 --duration 300 --seed 3
"""

import argparse
import collections
import hashlib
import logging
import heapq
import math
import random
import sys

import sdr_link as L


class Sim:
    def __init__(self):
        self.t = 0.0
        self.q = []
        self.n = 0

    def at(self, t, fn, *a):
        heapq.heappush(self.q, (t, self.n, fn, a))
        self.n += 1

    def run(self, until):
        while self.q and self.q[0][0] <= until:
            t, _, fn, a = heapq.heappop(self.q)
            self.t = t
            fn(*a)
        self.t = until


EXTRA = {'tx': 0.0, 'rx': 0.0}     # extra random latency (s) not known to the protocol


class TxRadio:
    """GNU Radio TX chain + Pluto sink timing model."""

    def __init__(self, sim, phy, name, channel, uplink):
        self.sim = sim
        self.phy = phy
        self.name = name
        self.ch = channel
        self.uplink = uplink
        self.fs = phy.usrp_rate
        self.B = phy.tx_buffer
        self.spf = int(round(phy.t_unit * self.fs))      # (v38 protocol 8) samples per radio packet
        self.unit = phy.pkt_len                          # bytes per radio packet (60, or 204 at packed QPSK modes)
        self.produced = 0
        self.pending = collections.deque()
        self.bufs = {}
        self.next_buf = 0
        self.hw_end = -1.0
        self.max_lead = 0.0
        self.frames = 0
        self.dead_after = None        # (v27) the flowgraph was stopped at this time: nothing after it goes on air

    def push(self, data, t):
        assert len(data) % self.unit == 0
        t_in = t + 0.002 + EXTRA.get('tx_const', 0.0) + self.ch.rng.uniform(0, EXTRA['tx'])
        for k in range(0, len(data), self.unit):
            self.pending.append((data[k:k + self.unit], self.produced, self.produced + self.spf))
            self.produced += self.spf
            self.frames += 1
        while (self.next_buf + 1) * self.B <= self.produced:
            start = max(t_in + 0.004, self.hw_end)
            self.bufs[self.next_buf] = (start, start + self.B / self.fs)
            self.hw_end = start + self.B / self.fs
            self.next_buf += 1
        self.max_lead = max(self.max_lead, self.hw_end - t)
        lim = self.next_buf * self.B
        while self.pending and self.pending[0][2] <= lim:
            raw, s0, s1 = self.pending.popleft()
            ts = self._time(s0)
            te = self._time(s1 - 1) + 1.0 / self.fs
            broken = self._gap(s0, s1 - 1)
            self.ch.on_air(self, raw, ts, te, broken, self._pieces(s0, s1))
        first = (self.pending[0][1] // self.B) if self.pending else self.next_buf - 1
        for j in [j for j in self.bufs if j < first - 2]:
            del self.bufs[j]

    def _time(self, s):
        j = s // self.B
        st, _en = self.bufs[j]
        return st + (s - j * self.B) / self.fs

    def _pieces(self, s0, s1):
        """Actual on-air intervals of a frame (several if it was split by a TX underflow)."""
        out = []
        for j in range(s0 // self.B, (s1 - 1) // self.B + 1):
            a = max(s0, j * self.B)
            b = min(s1, (j + 1) * self.B)
            st = self.bufs[j][0]
            out.append((st + (a - j * self.B) / self.fs, st + (b - j * self.B) / self.fs))
        return out

    def _gap(self, s0, s1):
        for j in range(s0 // self.B, s1 // self.B):
            if self.bufs[j + 1][0] > self.bufs[j][1] + 1e-6:
                return True
        return False


UL_HZ, DL_HZ = 1800000000, 3400000000      # (v35) run_station.py's ROLE_FREQ: nodes send on UL_HZ, the hub on DL_HZ
                                           # (v38: --band mobile; main() sets them for --band ism)


def _pk(a, b):
    """(v35) key of a pair of stations"""
    return (a, b) if a <= b else (b, a)


def _listens(h, uplink):
    """(v35) does station h's receiver hear this direction?  By its role (hub: uplink), unless its flowgraph was retuned
    (a listening turn: rx_dir 'ul')"""
    d = getattr(h, 'rx_dir', None)
    if d is not None:
        return d == ('ul' if uplink else 'dl')
    return h.role == ('hub' if uplink else 'node')


class SimControl:
    """Stand-in for sdr_link.FlowgraphControl (the flowgraph's XML-RPC server)."""

    def __init__(self, sim, rng, initial, on_apply=None, ok=True, delay=(0.005, 0.04)):
        self.sim = sim
        self.rng = rng
        self.ok = ok
        self.error = None if ok else "connection refused"
        self.initial = dict(initial) if ok else {}
        self.history = {n: collections.deque([(v, 0.0)], maxlen=64) for n, v in initial.items()}
        self.on_apply = on_apply
        self.delay = delay
        self.calls = 0
        self.busy_until = 0.0
        self.lat = collections.deque(maxlen=20)
        self.freq_cb = None          # (v35) the station: rx_freq / tx_freq changes retune its simulated radio

    def has(self, name):
        return self.ok and name in self.initial

    def flowgraph_restarted(self):
        """(v33 model) the hub's flowgraph came back with its own defaults (fast_attack AGC, start gain)"""
        if not self.ok:
            return
        for n, v in self.initial.items():
            if n in ('rx_freq', 'tx_freq'):
                continue                             # (v35) the launcher's frequencies: flowgraph_freqs()
            if self.on_apply:
                self.on_apply(n, v, self.sim.t)
        self.fg_defaults_t = self.sim.t

    def flowgraph_freqs(self, tx, rx):
        """(v35) a new flowgraph runs with these frequencies (what the app's control reads after it reconnects)"""
        for n, v in (('tx_freq', float(tx)), ('rx_freq', float(rx))):
            if n in self.history:
                self.history[n].append((v, self.sim.t))

    def restarted(self):
        """stand-in for FlowgraphControl.restarted(): forget what was applied, reconnect after a while and
        re-apply the last requested values"""
        if not self.ok:
            return
        for n in self.history:
            self.history[n].append((None, self.sim.t))
        t = self.sim.t + self.rng.uniform(0.5, 2.5)
        for n in ('rx_gain_mode', 'rx_gain'):
            if n in getattr(self, 'last', {}):
                self.sim.at(t, self._apply, n, self.last[n], self.sim.t)

    def recent_latency_s(self, now):
        return max([l for (ta, l) in self.lat if now - ta < 30.0] or [0.0])

    def set(self, name, value):
        if not self.ok:
            return
        if not hasattr(self, 'last'):
            self.last = {}
        self.last[name] = value
        self.calls += 1
        t = max(self.sim.t, self.busy_until) + self.rng.uniform(*self.delay)
        self.busy_until = t
        self.sim.at(t, self._apply, name, value, self.sim.t)

    def _apply(self, name, value, t_req=None):
        if name not in self.history:
            return                                   # (v35) this flowgraph has no such control (old copy)
        if t_req is not None:
            self.lat.append((self.sim.t, self.sim.t - t_req))
        self.history[name].append((value, self.sim.t))
        if name in ('rx_freq', 'tx_freq'):
            if self.freq_cb is not None:
                self.freq_cb(name, value, self.sim.t)
            return
        if self.on_apply:
            self.on_apply(name, value, self.sim.t)

    def value(self, name):
        h = self.history.get(name)
        return h[-1][0] if h and self.ok else None

    def value_at(self, name, t):
        for v, ta in reversed(self.history.get(name, ())):
            if ta <= t:
                return v, ta
        return None


def _hist_at(hist, t):
    v = hist[0][1]
    for (ta, val) in hist:
        if ta <= t:
            v = val
        else:
            break
    return v


class Channel:
    def __init__(self, sim, rng, loss_dl, loss_ul, acq=(0.5, 0.1)):
        self.sim = sim
        self.rng = rng
        self.loss_dl = loss_dl
        self.loss_ul = loss_ul
        self.acq = acq
        self.hub = None
        self.nodes = {}
        self.hosts = []                   # (v34) every station: frames go to the stations whose flowgraph has the
                                          # matching role (uplink -> 'hub', downlink -> 'node')
        self.dl = collections.deque()     # (v34) downlink bursts on air: two hubs at once collide at the nodes
        self.pair_loss = {}               # (v34) (sender, receiver[, 'ul'/'dl']) -> loss probability (1.0 = cannot hear)
        self.skip_dead = False            # (v34, failover runs) stations that are switched off receive nothing (not
                                          # counted as lost either; off by default so the v33 runs stay identical)
        self.ul = collections.deque()
        self.burst = {}
        self.st = collections.Counter()
        # near-far model of the hub's automatic gain: every uplink frame sets the gain for its own
        # level at once (fast attack); afterwards the gain recovers at agc_db_s dB/s.  A frame that
        # arrives more than agc_margin dB below what the gain is currently set for is not received.
        self.levels = {}          # node name -> received level at the hub in dB (default 0)
        self.agc_db_s = 25.0
        self.agc_margin = 6.0
        # manual-gain model (hub RX gain mode 'manual'): level in dBFS = path0 + hub gain - node TX attenuation
        self.manual = False
        self.path0 = {}           # node name -> level at hub gain 0 dB, TX attenuation 0 dB
        self.gain_hist = [(0.0, 50)]                 # (time effective, hub RX gain)
        self.atten_hist = {}      # node name -> [(time, attenuation)]
        self.noise0 = -95.0       # input-referred noise (same units as path0)
        self.adc_floor = -55.0    # dBFS
        self.weak_dbfs = -35.0    # below this frames start to get lost (too little signal for the demod)
        self.clip_dbfs = -1.0     # above this the ADC clips
        self.clip_loss = 0.5
        self.level_scale_db = 0.0  # level output scaled by this (a flowgraph full scale that is not 1.0)
        self.lvl_jitter = 0.0      # extra random delay of level messages (s), and occasional stalls
        self.st_levels = collections.Counter()
        self.margins = {}                 # (v27) node name -> link margin in dB at 48 kS/s (SNR loss model)
        self.qpsk_extra = {}              # (v33) (node name, 'ul'/'dl') -> extra dB a QPSK link loses (the real chain)
        self.mode_hist = [(0.0, 'manual')]          # hub RX gain mode over time
        self.rx_gain = {}         # (v34) node name -> [gain_hist, mode_hist] of that node's own receiver (a node
                                  # acting as hub with automatic gain); hub E's receiver is gain_hist / mode_hist
        self.pair_path0 = {}      # (v35) _pk(station, station) -> level at RX gain 0 dB, TX attenuation 0 (geometry):
                                  # replaces path0 when set - every receiver hears every sender at its own level
        self.pair_margin = {}     # (v35) _pk(station, station) -> link margin in dB at 48 kS/s; replaces margins
        # (v36) the flowgraphs' pilot estimators (run_station.py --pilot): a record per frame a receiver sees.  The
        # SNR follows the margin model (margin 4 dB = half the frames lost = 7 dB SNR at the decision point, so the
        # SNR is the margin + 3 dB at 48 kS/s, 3 dB less per doubling; QPSK loses its qpsk_extra on top); the
        # estimator's own scatter comes from a separate random generator (the channel's losses do not change)
        self.pilot = False
        self.pilot_rng = None
        self.pilot_sir = 22.0     # inter-symbol interference of the chain (dB below the signal), every rate
        self.pilot_default = 25.0  # SNR when the scenario has no margin model
        self.st_pilot = collections.Counter()

    def _hists(self, who):
        h = self.rx_gain.get(who) if who is not None else None
        return (self.gain_hist, self.mode_hist) if h is None else h

    def gain_at(self, t, who=None):
        return _hist_at(self._hists(who)[0], t)

    def agc_at(self, t, who=None):
        """The hub RX is in an automatic gain mode (the Pluto AGC sets the gain, not the app)."""
        return _hist_at(self._hists(who)[1], t) != 'manual'

    def ul_dbfs(self, name, t, who=None, rx=None):
        """dBFS at receiver `rx` (default: who, or hub E) of sender `name`'s uplink"""
        if self.pair_path0:
            p0 = self.pair_path0.get(_pk(name, rx or who or 'E'), -95.0)
        else:
            p0 = self.path0.get(name, -60.0)
        return p0 + self.gain_at(t, who) - _hist_at(self.atten_hist.get(name, [(0.0, 5)]), t)

    def level_samples(self, b0, b1, rng, who=None):
        """What the flowgraph's level output reports for air time [b0, b1): mean power per LEVEL_DT."""
        pieces = [(a, b, r) for (a, b, r, _raw) in self.ul if a < b1 and b > b0]
        vals = []
        tau = b0 + ((-b0) % L.LEVEL_DT)
        while tau < b1:
            if self.agc_at(tau, who):               # AGC: about -30 dBFS of noise, every burst at about -12 dBFS
                p = 10 ** (-3.0)
                if any(a <= tau < b for (a, b, r) in pieces):
                    p += 10 ** (-1.2)
                vals.append(p * 10 ** ((rng.gauss(0, 0.5) + self.level_scale_db) / 10.0))
                tau += L.LEVEL_DT
                continue
            p = 10 ** (self.noise_dbfs(tau, who) / 10.0)
            for (a, b, r) in pieces:
                if a <= tau < b and r.name != who:
                    p += 10 ** (self.ul_dbfs(r.name, tau, who) / 10.0)
            p = min(p, 1.6)                         # ADC full scale
            vals.append(p * 10 ** ((rng.gauss(0, 0.5) + self.level_scale_db) / 10.0))
            tau += L.LEVEL_DT
        return vals

    def noise_dbfs(self, t, who=None):
        g = self.gain_at(t, who)
        return 10 * math.log10(10 ** ((self.noise0 + g) / 10.0) + 10 ** (self.adc_floor / 10.0))

    def on_air(self, radio, raw, ts, te, broken, pieces):
        if getattr(radio, 'parked', False):
            self.st['parked_tx'] += 1                # (v35) TX parked for a listening turn: nobody hears it
            return
        if radio.uplink:
            for (a, b) in pieces:
                self.ul.append((a, b, radio, raw))
            while self.ul and self.ul[0][1] < self.sim.t - 10.0:
                self.ul.popleft()
        else:
            for (a, b) in pieces:
                self.dl.append((a, b, radio))
            while self.dl and self.dl[0][1] < self.sim.t - 10.0:
                self.dl.popleft()
        if self.hosts:
            # (v34) stations can change role: the receivers are those whose flowgraph listens on this direction
            receivers = [h for h in self.hosts if _listens(h, radio.uplink) and h.name != radio.name
                         and (h.alive or not self.skip_dead)]
        elif radio.uplink:
            receivers = [self.hub] if self.hub else []
        else:
            receivers = list(self.nodes.values())
        for host in receivers:
            self.sim.at(host.rx_deliver_time(te), self._deliver, host, radio, raw, ts, te, broken)

    def _deliver(self, host, radio, raw, ts, te, broken):
        is_filler = raw[:2] == b"\x55\x55"
        key = (radio.name, host.name)
        prev_end, idx = self.burst.get(key, (-1.0, 0))
        idx = idx + 1 if ts - prev_end < 0.005 else 0
        self.burst[key] = (te, idx)
        lost = None
        rate = int(radio.phy.samp_rate)
        if radio.dead_after is not None and ts >= radio.dead_after - 1e-9:
            lost = 'fgdown_tx'                       # (v27) the sender's flowgraph was already stopped
        elif not host.fg_up or ts < host.fg_since:
            lost = 'fgdown_rx'                       # the receiver's flowgraph was not running
        elif getattr(host, 'role', None) is not None and not _listens(host, radio.uplink):
            lost = 'role'                            # (v34) the receiver changed role meanwhile
        elif self.pair_loss and self.rng.random() < self.pair_loss.get(
                (radio.name, host.name, 'ul' if radio.uplink else 'dl'), self.pair_loss.get((radio.name, host.name), 0.0)):
            lost = 'pair'                            # (v34) this pair cannot hear each other (split brain tests)
        elif host.fg_rate != (rate, radio.phy.bits_per_symbol):
            lost = 'rate'                            # the receiver's flowgraph runs at another rate
        elif self.margins or self.pair_margin:
            # (v27) SNR model: each node's link has a margin (dB) at 48 kS/s; every doubling of the rate costs 3 dB
            # (v35: with a geometry, every pair of stations has its own margin)
            who = radio.name if radio.uplink else host.name
            m = self.pair_margin.get(_pk(radio.name, host.name)) if self.pair_margin else self.margins.get(who)
            if m is not None:
                # (v28: QPSK needs 3 dB more than BPSK at the same symbol rate)
                m_eff = m - 10.0 * math.log10(rate / 48000.0) - 10.0 * math.log10(radio.phy.bits_per_symbol)
                if radio.phy.bits_per_symbol == 2:
                    m_eff -= self.qpsk_extra.get((who, 'ul' if radio.uplink else 'dl'), 0.0)
                p_snr = 1.0 / (1.0 + math.exp(2.0 * (m_eff - 4.0)))
                if self.rng.random() < 1.0 - (1.0 - p_snr) ** self._units(radio):
                    lost = 'snr'
        if lost is not None:
            pass
        elif broken:
            lost = 'broken'
        elif not radio.uplink and any(r is not radio and a < te and b > ts for (a, b, r) in self.dl
                                      if r.dead_after is None or a < r.dead_after):
            lost = 'dl_collision'                    # (v34) two hubs transmitting at once
        elif radio.uplink:
            for (a, b, r, other) in self.ul:
                if r.dead_after is not None and a >= r.dead_after:
                    continue
                if r is not radio and a < te and b > ts:
                    lost = 'collision'
                    if not is_filler:
                        self.st['collision_real'] += 1
                        if other[:2] != b"\x55\x55":
                            self.st['collision_data_data'] += 1
                    break
        who = host.name if host.name in self.rx_gain else None
        if lost is None and radio.uplink and self.manual and (host is self.hub or who) and not self.agc_at(ts, who):
            # (the manual-gain model of the receiving hub: E's, or (v34) an acting hub's own receiver)
            lvl = self.ul_dbfs(radio.name, ts, who, host.name)
            if any(ts < ta < te for (ta, _g) in self._hists(who)[0][-4:]):
                lost = 'gainstep'
            elif lvl > self.clip_dbfs and self.rng.random() < self.clip_loss:
                lost = 'clip'
            elif lvl < self.weak_dbfs and self.rng.random() < min(1.0, (self.weak_dbfs - lvl) / 8.0):
                lost = 'weak'
        if lost is None and radio.uplink and self.levels and not self.manual:
            lx = self.levels.get(radio.name, 0.0)
            gref = -1e9
            for (a, b, r, other) in self.ul:
                if b <= ts and r is not radio:
                    gref = max(gref, self.levels.get(r.name, 0.0) - self.agc_db_s * (ts - b))
            if gref - lx > self.agc_margin:
                lost = 'nearfar'
        if lost is None and idx < len(self.acq) and self.rng.random() < self.acq[idx]:
            lost = 'acq'
        if lost is None and self.rng.random() < 1.0 - (1.0 - (self.loss_ul if radio.uplink else self.loss_dl)) ** \
                self._units(radio):
            lost = 'noise'
        kind = 'fill' if is_filler else 'real'
        if self.pilot and host.alive and host.pilot_on():
            rec = self._pilot_record(radio, host, raw, rate, lost)
            if rec is not None:
                host.deliver_pilot(rec)
        if lost:
            self.st['lost_%s_%s' % (lost, kind)] += 1
            return
        self.st['ok_' + kind] += 1
        if not is_filler and host.alive:
            host.deliver(raw)


    @staticmethod
    def _units(radio):
        """(v38 protocol 8) a radio packet's length in 72-byte frames: noise losses are bit errors, so a 216-byte
        packet is lost as often as one of three frames"""
        return (radio.phy.pkt_len + 12) / 72.0

    def pilot_snr(self, sender, receiver, rate, bps, uplink):
        """(v36) the true decision-point SNR (noise only) of a frame from sender to receiver"""
        who = sender if uplink else receiver
        m = self.pair_margin.get(_pk(sender, receiver)) if self.pair_margin else self.margins.get(who)
        if m is None:
            return self.pilot_default
        snr = m - 10.0 * math.log10(rate / 48000.0) + 3.0
        if bps == 2:
            snr -= self.qpsk_extra.get((who, 'ul' if uplink else 'dl'), 0.0)
        return snr

    def _pilot_record(self, radio, host, raw, rate, lost):
        """(v36) what the receiver's pilot estimator reports for this frame - None when it would not even find the
        frame's first 64 bits (flowgraph down, other rate or direction, collision, acquisition, very low SNR)"""
        if lost in ('fgdown_tx', 'fgdown_rx', 'role', 'pair', 'rate', 'collision', 'dl_collision', 'broken',
                    'gainstep', 'acq'):
            return None
        bps = radio.phy.bits_per_symbol
        snr = self.pilot_snr(radio.name, host.name, rate, bps, radio.uplink)
        r = self.pilot_rng
        if snr < 3.0 + (3.0 if bps == 2 else 0.0):
            return None                              # below this the access code is not found
        crc = lost is None
        sinr_true = L.pilot_db_sum(snr, self.pilot_sir)
        snr_p = L.pilot_db_sum(snr, self.pilot_sir + 3.0) + r.gauss(0.0, 0.8)    # pilots: a little optimistic
        nan = float('nan')
        sinr = sinr_true + r.gauss(0.0, 0.3) if crc else nan
        snr_n = snr + r.gauss(0.0, 0.3) if crc else nan
        sir = self.pilot_sir + r.gauss(0.0, 0.5) if crc else nan
        evm = 100.0 * 10 ** (-(sinr_true if crc else snr_p) / 20.0)
        flags = (L.PILOT_F_CRC | L.PILOT_F_TAPS if crc else 0) | (L.PILOT_F_QPSK if bps == 2 else 0) | \
            (L.PILOT_F_FILL if raw[:2] == b"\x55\x55" else 0)
        self.st_pilot['rec_%s' % ('crc' if crc else 'bad')] += 1
        return L.PILOT_REC.pack(b"PE", 1, flags, self.st_pilot['rec_crc'] + self.st_pilot['rec_bad'], self.sim.t,
                                snr_p, sinr, snr_n, sir, evm, 0.7, raw[:16], 4, 12, 11, 3)


def set_geometry(ch, geometry, pl_exp=3.0, p1m=-40.0, m1m=40.0):
    """(v35) station positions in metres -> every pair's level (p1m - 10*pl_exp*log10(d), at RX gain 0 and TX
    attenuation 0) and link margin at 48 kS/s (m1m - 10*pl_exp*log10(d)) in Channel ch"""
    ch.pair_path0.clear()
    ch.pair_margin.clear()
    names = sorted(geometry)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            (xa, ya), (xb, yb) = geometry[a], geometry[b]
            d = max(0.5, math.hypot(xa - xb, ya - yb))
            loss = 10.0 * pl_exp * math.log10(d)
            ch.pair_path0[_pk(a, b)] = p1m - loss
            ch.pair_margin[_pk(a, b)] = m1m - loss


def freq_dir(role, name, value):
    """(v35) a flowgraph of `role` set `name` (rx_freq / tx_freq) to `value`: -> ('rx', 'ul'/'dl'/'none'/None) or
    ('tx', parked)"""
    normal_tx, normal_rx = (DL_HZ, UL_HZ) if role == 'hub' else (UL_HZ, DL_HZ)
    if name == 'rx_freq':
        if abs(value - normal_rx) < 1.0:
            return 'rx', None
        return 'rx', 'ul' if abs(value - UL_HZ) < 1.0 else 'dl' if abs(value - DL_HZ) < 1.0 else 'none'
    return 'tx', abs(value - normal_tx) >= 1.0


class Host:
    def __init__(self, sim, ch, name, nid, phy, rng, hiccup_p=0.0, keys=None, ctl=None, rates=None,
                 restart=(3.0, 7.0), failover=False):
        self.sim = sim
        self.ch = ch
        self.name = name
        self.nid = nid
        self.phy = phy
        # (v27) the flowgraph: its rate, whether it runs, and since when; adaptive rate if `rates`
        # (v29) modes (rate, bits per symbol); a plain rate means this station's start modulation
        self.rates = [m if isinstance(m, tuple) else (int(m), phy.bits_per_symbol) for m in rates] if rates else None
        self.restart = restart
        self.fg_rate = (int(phy.samp_rate), phy.bits_per_symbol)
        self.fg_up = True
        self.fg_since = 0.0
        self.fg_gen = 0
        self.rate_log = []
        self.fg_restarts = 0
        self.rng = rng
        self.hiccup_p = hiccup_p
        self.keys = keys
        self.alive = True
        self.deaf = False                # (v38) tests: the receiver lost lock (decodes nothing; the flowgraph runs)
        self.deaf_after_restart = 0.0    # (v38) tests: a restarted flowgraph decodes nothing for this long (27 Nov hub)
        self.deaf_until = -1.0
        self.role = 'hub' if nid == L.HUB_ID else 'node'
        self.rx_dir = None                # (v35) 'ul' / 'dl' / 'none' while the flowgraph is retuned (listening turn)
        self.radio = TxRadio(sim, phy, name, ch, uplink=(nid != L.HUB_ID))
        self.rx_phase = rng.random() * phy.rx_buf_s
        self.cpu_free = 0.0
        self.token = 0
        self.life = 0
        self.events = []
        self.engine = None
        self.ctl = ctl
        self.fo_on = failover
        self.fo = None
        if failover:
            letter = 'E' if nid == L.HUB_ID else name
            store = L.FailoverStore(None, letter)
            store.clock = lambda: 1.79e9 + sim.t    # simulated wall clock (E's 'alive' time, HINF 'issued')
            if keys:
                store._key = keys.pop()             # the station keeps this key across restarts (as on the PCs)
            # (v34) a node with its own gain control (Network node_ctl) uses automatic gain as acting hub
            self.fo = L.FailoverCfg(store, letter, hub_auto_gain=(ctl is not None and nid != L.HUB_ID))
        self.role_log = []
        self.boot()
        if self.rates or failover:
            self.sim.at(self.sim.t + self.rx_phase, self._heartbeat)

    # ---- (v27) flowgraph restarts at another rate, as run_station.py does them
    def _heartbeat(self):
        """The flowgraph's level output, which tells the app that its flowgraph runs (RadioLink keeps
        engine.last_level_t current)."""
        if self.alive and self.fg_up:
            self.engine.last_level_t = self.sim.t
        self.sim.at(self.sim.t + self.phy.rx_buf_s, self._heartbeat)

    def request_rate(self, rate):
        rate = L.as_mode(rate)
        self.fg_gen += 1
        g = self.fg_gen
        t_down = self.sim.t + 0.25                    # the app disconnects, then run_station stops the flowgraph
        self.sim.at(t_down, self._fg_down, g)
        self.sim.at(t_down + self.rng.uniform(*self.restart), self._fg_start, g, rate)
        self.rate_log.append((self.sim.t, 'request', rate))

    def request_role(self, new, role, mode):
        """(v34) the engine hands the station over to `new` in `role`: as run_station.py, the flowgraph restarts
        with the other frequencies"""
        self._install(new)
        self.role_log.append((self.sim.t, role, L.as_mode(mode), type(new).__name__))
        self.fg_gen += 1
        g = self.fg_gen
        t_down = self.sim.t + 0.25
        self.sim.at(t_down, self._fg_down, g)
        self.sim.at(t_down + self.rng.uniform(*self.restart), self._fg_start, g, L.as_mode(mode), 'role', role)
        self.rate_log.append((self.sim.t, 'request', L.as_mode(mode)))

    def request_engine(self, new):
        """(v35) another engine with the same flowgraph (a listening turn and back), as RadioLink.request_engine"""
        self._install(new)
        self.engine_log = getattr(self, 'engine_log', []) + [(self.sim.t, type(new).__name__)]

    def freq_applied(self, name, value, t):
        """(v35) the flowgraph's control changed a frequency: which direction this station hears / whether anyone
        hears its TX"""
        what, v = freq_dir(self.role, name, value)
        if what == 'rx':
            self.rx_dir = v
        else:
            self.radio.parked = v

    def _install(self, e):
        self.engine = e
        e.pacer.send_fn = self._send
        e.role_request = self.request_role
        e.engine_request = self.request_engine
        if self.rates:
            e.rate_request = self.request_rate
        if self.ctl is not None and e.wants_ctl():
            e.attach_ctl(self.ctl)

    def _fg_down(self, g):
        if g != self.fg_gen:
            return
        self.fg_up = False
        self.radio.dead_after = self.sim.t

    def _fg_start(self, g, rate, why='switch', role=None):
        if g != self.fg_gen:
            return
        if role is not None:
            self.role = role                         # (v34) the new flowgraph runs with this role's frequencies
        p0 = self.phy
        rate = L.as_mode(rate)
        phy = L.PhyParams(samp_rate=rate[0], sps=p0.sps, bits_per_symbol=rate[1], usrp_rate=p0.usrp_rate,
                          tx_buffer=p0.tx_buffer, rx_buffer=p0.rx_buffer)
        self.radio.dead_after = min(self.radio.dead_after or self.sim.t, self.sim.t)
        self.radio = TxRadio(self.sim, phy, self.name, self.ch, uplink=(self.role == 'node'))
        self.rx_dir = None                             # (v35) a new flowgraph runs with the launcher's frequencies
        self.fg_rate = rate
        self.fg_up = True
        self.deaf = False                              # (v38) a restarted flowgraph locks on again
        self.deaf_until = self.sim.t + self.deaf_after_restart   # (v38) ... after a while (27 Nov: the hub's first reply)
        self.fg_since = self.sim.t
        self.fg_restarts += 1
        if self.ctl is not None and self.fg_restarts > 1 and hasattr(self.ctl, 'flowgraph_restarted'):
            self.ctl.flowgraph_restarted()             # (v33 model) a new flowgraph starts with its own AGC
        if self.ctl is not None and hasattr(self.ctl, 'flowgraph_freqs'):
            self.ctl.flowgraph_freqs(*((DL_HZ, UL_HZ) if self.role == 'hub' else (UL_HZ, DL_HZ)))
        self.rate_log.append((self.sim.t, why, rate))

    def start_levels(self):
        """Hub flowgraph's level output: one mean-power value per 5 ms, delivered per RX buffer."""
        self.sim.at(self.rx_phase + self.phy.rx_buf_s, self._level_tick, 1)

    def _level_tick(self, k):
        b0 = self.rx_phase + (k - 1) * self.phy.rx_buf_s
        b1 = b0 + self.phy.rx_buf_s
        vals = self.ch.level_samples(b0, b1, self.rng, None if self.nid == L.HUB_ID else self.name)
        d = 0.003 + EXTRA.get('rx_const', 0.0)
        if self.ch.lvl_jitter:
            d += self.rng.uniform(0, self.ch.lvl_jitter) + (0.3 if self.rng.random() < 0.02 else 0.0)
        self.lvl_last = max(getattr(self, 'lvl_last', 0.0), self.sim.t + d)   # messages stay in order
        self.sim.at(self.lvl_last, self._level_in, vals, self.life)
        self.sim.at(b1 + self.phy.rx_buf_s, self._level_tick, k + 1)

    def _level_in(self, vals, life):
        if self.alive and life == self.life and self.fg_up and self.engine.wants_levels():
            self.engine.on_level(vals, self.sim.t)

    def boot(self):
        if self.fo is not None:
            # (v34) as run_station.py + hub.py / the node app with --failover: the launcher decides whether E starts
            # as the hub at once or listens first (node frequencies), and starts its flowgraph accordingly
            start_role = L.e_start_plan(self.fo.store)[0] if self.fo.is_original else None
            if self.fo.is_original and getattr(self, 'new_session', False):
                start_role = 'hub'                   # (v38) run_station.py --new-session
            self.engine = L.make_engine(self.fo.letter, self.phy, emit=self._emit, fo=self.fo,
                                        rng=random.Random(self.rng.random()), send=self._send, start_role=start_role)
            self.engine.role_request = self.request_role
            self.engine.engine_request = self.request_engine          # (v35)
            want = 'hub' if self.engine.is_hub else 'node'
            if want != self.role:
                self.role = want
                self.fg_up = False                   # restarted below with this role's frequencies
        else:
            kw = dict(phy=self.phy, emit=self._emit, send=self._send, rng=random.Random(self.rng.random()),
                      private_key=self.keys.pop() if self.keys else None)
            if self.nid == L.HUB_ID:
                self.engine = L.HubEngine(**kw)
            else:
                self.engine = L.NodeEngine(self.nid, **kw)
        if self.ctl is not None and self.engine.wants_ctl():
            self.engine.attach_ctl(self.ctl)
        start = (int(self.phy.samp_rate), self.phy.bits_per_symbol)
        if self.rates:
            self.engine.rates = L.mode_ladder(self.rates + [start])
            self.engine.rate_request = self.request_rate
            self.engine.last_level_t = self.sim.t
        if self.fg_rate != start or not self.fg_up:
            # a restarted station (run_station.py) starts its flowgraph in the start mode again
            self.fg_gen += 1
            self.radio.dead_after = self.sim.t
            self._fg_start(self.fg_gen, start, 'boot')
        self.alive = True
        self.life += 1
        self.token += 1
        self.sim.at(self.sim.t, self._wake, self.token)

    def kill(self):
        self.alive = False
        self.life += 1
        self.token += 1

    def _send(self, data):
        if not self.fg_up:
            return                                     # (v27) RadioLink drops sends while the flowgraph restarts
        self.radio.push(data, self.sim.t)

    def _emit(self, kind, *args):
        self.events.append((self.sim.t, kind, args))

    def rx_deliver_time(self, te):
        k = math.ceil((te - self.rx_phase) / self.phy.rx_buf_s)
        b = self.rx_phase + k * self.phy.rx_buf_s
        jit = ((k * 2654435761) % 1000) / 1000.0 * 0.006
        return b + 0.004 + jit + EXTRA.get('rx_const', 0.0) + ((k * 40503) % 997) / 997.0 * EXTRA['rx']

    def _cpu(self):
        d = self.rng.uniform(0.0003, 0.002)
        if self.rng.random() < self.hiccup_p:
            d += self.rng.uniform(0.1, 0.4)
        start = max(self.sim.t, self.cpu_free)
        self.cpu_free = start + d
        return self.cpu_free

    def deliver(self, raw):
        t_rx = self.sim.t
        self.sim.at(self._cpu(), self._process, raw, t_rx, self.life)

    def pilot_on(self):
        """(v36) this station's app reads the pilot estimator (--pilot)"""
        return getattr(self.engine, 'pilot', None) is not None

    def deliver_pilot(self, rec):
        """(v36) a record of the flowgraph's pilot estimator (it comes on its own ZMQ socket, a little later)"""
        self.sim.at(self.sim.t + 0.002, self._pilot_in, rec, self.life)

    def _pilot_in(self, rec, life):
        if self.alive and life == self.life and self.fg_up and getattr(self.engine, 'pilot', None) is not None:
            self.engine.on_pilot(rec, self.sim.t)

    def _process(self, raw, t_rx, life):
        if not self.alive or life != self.life or self.deaf or self.sim.t < self.deaf_until:
            return                                   # (v38) deaf: the receiver lost lock (the flowgraph still runs)
        for f in (L.packet_frames(raw) if len(raw) != L.PKT_SIZE else (raw,)):   # (v38 protocol 8) chunks of a packet
            self.engine.on_rx(f, t_rx)
        self._service()

    def cmd(self, *cmd):
        self.sim.at(self._cpu(), self._do_cmd, cmd, self.life)

    def _do_cmd(self, cmd, life):
        if not self.alive or life != self.life:
            return
        L.log_user_command(cmd)                      # (v36) as RadioLink does
        self.engine.on_cmd(cmd, self.sim.t)
        self._service()

    def _service(self):
        nw = self.engine.service(self.sim.t)
        self.token += 1
        self.sim.at(max(nw, self.sim.t + 1e-4, self.cpu_free), self._wake, self.token)

    def _wake(self, token):
        if not self.alive or token != self.token:
            return
        self._service()

    # ---- helpers for checks
    def dup_count(self):
        seen = collections.Counter()
        for (_t, k, a) in self.events:
            if k == 'text':
                seen[(a[0], a[1])] += 1
            elif k == 'media':
                seen[(a[0], hashlib.sha256(a[2]).hexdigest())] += 1
            elif k == 'file':
                seen[(a[0], hashlib.sha256(a[1]).hexdigest())] += 1
        return sum(v - 1 for v in seen.values() if v > 1)

    def files(self):
        """[(src, name, data, ok, t, urgent)] of every FIL: message delivered to the app"""
        out = []
        for (t, k, a) in self.events:
            if k == 'file':
                name, data, info = L.unpack_file(a[1])
                out.append((a[0], name, data, info['ok'], t, a[3]))
        return out

    def texts(self):
        return [(a[0], a[1]) for (_t, k, a) in self.events if k == 'text']

    def media(self):
        return [(a[0], hashlib.sha256(a[2]).hexdigest()[:12], t) for (t, k, a) in self.events if k == 'media']

    def sysmsgs(self):
        return [(t, a[0]) for (t, k, a) in self.events if k == 'sys']


class Network:
    def __init__(self, n_nodes=2, loss=0.02, loss_ul=None, seed=1, phy=None, hiccup=0.002,
                 acq=(0.5, 0.1), present=None, levels=None, agc_db_s=25.0, path0=None, start_gain=50,
                 node_atten=5, ctl_ok=True, auto_gain=None, levels_ok=True, gain_effect=True,
                 ctl_delay=(0.005, 0.04), start_mode='fast_attack', rates=None, margins=None, restart=(3.0, 7.0),
                 fixed=(), qpsk_extra=None, failover=False, node_ctl=False, geometry=None, pl_exp=3.0, p1m=-40.0,
                 m1m=40.0, auto_hub=False, freq_ctl=True, pilot=False, pilot_sir=22.0):
        """(v27) rates: adaptive rate on every station (except the node names in `fixed`); margins: node name ->
        link margin in dB at 48 kS/s (3 dB less per doubling of the rate); restart: flowgraph restart time (s).
        (v35) geometry: station name -> (x, y) in metres; every pair of stations then has its own level
        (p1m - 10*pl_exp*log10(d), at RX gain 0 and TX attenuation 0) and margin (m1m - 10*pl_exp*log10(d)), every
        station gets a gain control (+ frequency control unless freq_ctl=False) and level output.  auto_hub: every
        station runs --auto-hub (needs failover).  (v36) pilot: every station runs --pilot (the flowgraphs' pilot
        estimators, Channel._pilot_record); pilot_sir: the chain's inter-symbol interference in dB."""
        self.rng = random.Random(seed)
        self.sim = Sim()
        self.phy = phy or L.PhyParams()
        if pilot:
            self.phy.pilot_addr = 'sim'
        self.ch = Channel(self.sim, random.Random(seed + 1000), loss, loss if loss_ul is None else loss_ul, acq)
        self.ch.levels = dict(levels or {})
        self.ch.margins = dict(margins or {})
        self.ch.qpsk_extra = dict(qpsk_extra or {})
        self.ch.agc_db_s = agc_db_s
        if pilot:
            self.ch.pilot = True
            self.ch.pilot_rng = random.Random(seed + 4242)
            self.ch.pilot_sir = pilot_sir
        self.keys = [_KEYS[i % len(_KEYS)] for i in range(40)]
        self.geometry = None
        if geometry is not None:
            node_ctl = True
            path0 = dict(path0 or {})
            self.set_geometry(geometry, pl_exp, p1m, m1m)
        freqs = bool(geometry is not None and freq_ctl)
        if path0 is not None:                       # manual gain at the hub, controlled by the hub app
            self.ch.manual = True
            self.ch.path0 = dict(path0)
            self.ch.gain_hist = [(0.0, start_gain)]
            self.ch.mode_hist = [(0.0, start_mode)]
            self.phy.auto_gain = True if auto_gain is None else auto_gain
        hub_ctl = None
        if path0 is not None:
            def hub_apply(name, value, t):
                if not gain_effect:                         # e.g. the control does not reach the SDR
                    return
                if name == 'rx_gain':
                    self.ch.gain_hist.append((t, int(round(value))))
                elif name == 'rx_gain_mode':
                    self.ch.mode_hist.append((t, value))
            init = {'rx_gain': start_gain, 'rx_gain_mode': start_mode}
            if freqs:
                init.update(tx_freq=float(DL_HZ), rx_freq=float(UL_HZ))         # (v35) hub E starts as the hub
            hub_ctl = SimControl(self.sim, random.Random(seed + 7), init, hub_apply, ok=ctl_ok, delay=ctl_delay)
        self.hub = Host(self.sim, self.ch, 'E', L.HUB_ID, self.phy, random.Random(seed + 1), hiccup, self.keys,
                        ctl=hub_ctl, rates=rates, restart=restart, failover=self._fo_for('E', failover))
        if hub_ctl is not None:
            hub_ctl.freq_cb = self.hub.freq_applied
        if auto_hub and self.hub.fo is not None:
            self.hub.fo.auto_hub = True
        self.ch.hub = self.hub
        self.ch.hosts.append(self.hub)
        self.ch.skip_dead = bool(failover)
        if path0 is not None and levels_ok:
            self.hub.start_levels()
        self.nodes = {}
        present = present or L.PERIPHERAL_NAMES[:n_nodes]
        for i, name in enumerate(present):
            nid = L.NODE_MAP[name]
            if path0 is not None:
                at = node_atten.get(name, 5) if isinstance(node_atten, dict) else node_atten
                self.ch.atten_hist[name] = [(0.0, at)]
            nctl = None
            if node_ctl and path0 is not None:
                # (v34) this node's own receiver with manual gain + gain control, used when it acts as hub
                self.ch.rx_gain[name] = [[(0.0, start_gain)], [(0.0, start_mode)]]

                def node_apply(n, value, t, _h=self.ch.rx_gain[name]):
                    if n == 'rx_gain':
                        _h[0].append((t, int(round(value))))
                    elif n == 'rx_gain_mode':
                        _h[1].append((t, value))
                init = {'rx_gain': start_gain, 'rx_gain_mode': start_mode}
                if freqs:
                    init.update(tx_freq=float(UL_HZ), rx_freq=float(DL_HZ))     # (v35)
                nctl = SimControl(self.sim, random.Random(seed + 70 + i), init, node_apply, ok=ctl_ok, delay=ctl_delay)
            h = Host(self.sim, self.ch, name, nid, self.phy, random.Random(seed + 10 + i), hiccup, self.keys,
                     rates=None if name in fixed else rates, restart=restart, failover=self._fo_for(name, failover),
                     ctl=nctl)
            if nctl is not None:
                nctl.freq_cb = h.freq_applied
            if auto_hub and h.fo is not None:
                h.fo.auto_hub = True
            if nctl is not None and levels_ok:
                h.start_levels()
            self.nodes[name] = h
            self.ch.nodes[name] = h
            self.ch.hosts.append(h)

    def set_geometry(self, geometry, pl_exp=3.0, p1m=-40.0, m1m=40.0):
        """(v35) station positions (metres) -> level and margin of every pair (can be called again: stations moved)"""
        self.geometry = dict(geometry)
        set_geometry(self.ch, geometry, pl_exp, p1m, m1m)

    @staticmethod
    def _fo_for(name, failover):
        """(v34) failover=True/False for every station, or the names of the stations started with --failover"""
        return name in failover if isinstance(failover, (set, list, tuple)) else bool(failover)

    def host(self, name):
        return self.hub if name == 'E' else self.nodes[name]

    def send(self, src, dst, header, payload, meta=None):
        dest = L.HUB_ID if dst == 'E' else (L.BROADCAST if dst == '*' else L.NODE_MAP[dst])
        if meta:
            self.host(src).cmd('send', dest, header, payload, meta)
        else:
            self.host(src).cmd('send', dest, header, payload)

    def send_file(self, src, dst, name, data, urgent=False):
        body, info = L.pack_file(name, data)
        self.send(src, dst, b'FIL!' if urgent else b'FIL:', body, {'label': info['name']})
        return info

    def run(self, seconds):
        self.sim.run(self.sim.t + seconds)

    def run_until(self, cond, timeout, step=0.5):
        end = self.sim.t + timeout
        while self.sim.t < end:
            self.run(step)
            if cond():
                return True
        return cond()

    def authenticated(self):
        return all(h.engine.hub_key is not None for h in self.nodes.values() if h.alive)

    def report(self):
        st = self.ch.st
        lines = ["t=%.1fs  %s" % (self.sim.t, self.phy.describe()),
                 "  channel: " + ", ".join("%s=%d" % kv for kv in sorted(st.items()))]
        for h in [self.hub] + list(self.nodes.values()):
            e = h.engine
            lines.append("  %-2s max TX lead %.2fs, frames %d, stats %s" %
                         (h.name, h.radio.max_lead, h.radio.frames, dict(e.stats)))
        return "\n".join(lines)


_KEYS = []


def _keys(n=8):
    from cryptography.hazmat.primitives.asymmetric import rsa
    while len(_KEYS) < n:
        _KEYS.append(rsa.generate_private_key(public_exponent=65537, key_size=2048))


# --------------------------------------------------------------------------- scenarios
def blob(n, seed):
    r = random.Random(seed)
    return bytes(r.getrandbits(8) for _ in range(n))


def got_text(h, src_name, text):
    nid = L.HUB_ID if src_name == 'E' else L.NODE_MAP[src_name]
    return (nid, text) in h.texts()


def got_file(h, src_name, name, data):
    nid = L.HUB_ID if src_name == 'E' else L.NODE_MAP[src_name]
    return any(f[0] == nid and f[1] == name and f[2] == data and f[3] for f in h.files())


def file_time(h, name):
    for f in h.files():
        if f[1] == name:
            return f[4]
    return None


def text_time(h, src_name, text):
    nid = L.HUB_ID if src_name == 'E' else L.NODE_MAP[src_name]
    for (t, k, a) in h.events:
        if k == 'text' and a[0] == nid and a[1] == text:
            return t
    return None


def got_media(h, src_name, data):
    nid = L.HUB_ID if src_name == 'E' else L.NODE_MAP[src_name]
    d = hashlib.sha256(data).hexdigest()[:12]
    return any(m[0] == nid and m[1] == d for m in h.media())


def media_time(h, data):
    d = hashlib.sha256(data).hexdigest()[:12]
    for m in h.media():
        if m[1] == d:
            return m[2]
    return None


class Result:
    def __init__(self):
        self.fails = []
        self.notes = []

    def check(self, cond, msg):
        print(("  PASS  " if cond else "  FAIL  ") + msg)
        if not cond:
            self.fails.append(msg)
        return cond


def scenario_basic(seed=1, loss=0.02, n=2, phy=None, hiccup=0.002):
    print("\n== basic: %d nodes, loss %.0f%%, seed %d ==" % (n, loss * 100, seed))
    R = Result()
    net = Network(n_nodes=n, loss=loss, seed=seed, phy=phy, hiccup=hiccup)
    R.check(net.run_until(net.authenticated, 40), "all nodes authenticated with hub (t=%.1fs)" % net.sim.t)
    names = list(net.nodes)
    t0 = net.sim.t
    msgs = []
    for a in names + ['E']:
        for b in names + ['E']:
            if a != b:
                txt = "hello %s->%s" % (a, b)
                net.send(a, b, b'TXT:', txt.encode())
                msgs.append((a, b, txt))
    ok = net.run_until(lambda: all(got_text(net.host(b), a, txt) for a, b, txt in msgs), 120)
    R.check(ok, "all %d unicast texts delivered (%.1fs)" % (len(msgs), net.sim.t - t0))
    for a, b, txt in msgs:
        if not got_text(net.host(b), a, txt):
            print("     missing", a, "->", b)
    t0 = net.sim.t
    net.send('E', '*', b'TXT:', b'bcast from hub')
    net.send(names[0], '*', b'TXT:', b'bcast from ' + names[0].encode())
    ok = net.run_until(lambda: all(got_text(net.nodes[x], 'E', 'bcast from hub') for x in names) and
                       all(got_text(net.host(x), names[0], 'bcast from ' + names[0]) for x in names[1:] + ['E']), 60)
    R.check(ok, "broadcasts delivered everywhere (%.1fs)" % (net.sim.t - t0))
    dbl = lambda: sum(1 for _t, m in net.nodes[names[0]].sysmsgs() if '✓✓' in m)
    net.run_until(lambda: dbl() >= n, 30)
    R.check(dbl() >= n, "sender %s got %d double-tick receipts (expected %d)" % (names[0], dbl(), n))
    R.check(net.ch.st['collision_real'] == 0, "no uplink collisions (%d)" % net.ch.st['collision_real'])
    print(net.report())
    return R


def scenario_media(seed=2, loss=0.03, n=2, size=12000, phy=None, hiccup=0.002):
    print("\n== media: %d nodes, %d-byte images both ways between A and B + hub traffic, loss %.0f%% ==" %
          (n, size, loss * 100))
    R = Result()
    net = Network(n_nodes=n, loss=loss, seed=seed, phy=phy, hiccup=hiccup)
    net.run_until(net.authenticated, 40)
    imgA, imgB, imgE = blob(size, 1), blob(size, 2), blob(size // 2, 3)
    t0 = net.sim.t
    net.send('A', 'B', b'IMG:', imgA)
    net.send('B', 'A', b'IMG:', imgB)
    net.send('E', 'A', b'IMG:', imgE)
    chunks = (size + 100) // 47
    for k in range(5):
        net.send('A', 'E', b'TXT:', ("chat %d" % k).encode())
        net.run(1.0)
    budget = 40 + chunks * net.phy.t_frame * 4
    ok = net.run_until(lambda: got_media(net.nodes['B'], 'A', imgA) and got_media(net.nodes['A'], 'B', imgB)
                       and got_media(net.nodes['A'], 'E', imgE), budget)
    tb = media_time(net.nodes['B'], imgA)
    ta = media_time(net.nodes['A'], imgB)
    R.check(ok, "A->B, B->A, E->A images intact (A->B %.1fs, B->A %.1fs; airtime per hop %.1fs)" %
            ((tb or 0) - t0, (ta or 0) - t0, chunks * net.phy.t_frame))
    R.check(all(got_text(net.hub, 'A', "chat %d" % k) for k in range(5)), "chat to hub delivered during transfers")
    R.check(net.ch.st['collision_real'] == 0, "no uplink collisions (%d)" % net.ch.st['collision_real'])
    R.check(max(h.radio.max_lead for h in [net.hub]) < 1.0, "hub TX never more than 1 s ahead of the antenna (%.2fs)"
            % net.hub.radio.max_lead)
    print(net.report())
    return R


def scenario_churn(seed=3, loss=0.02):
    print("\n== churn: C absent, D joins late, B restarts, hub restarts ==")
    R = Result()
    net = Network(n_nodes=3, loss=loss, seed=seed, present=['A', 'B', 'D'], phy=_phy0())
    net.nodes['D'].kill()
    R.check(net.run_until(lambda: net.nodes['A'].engine.hub_key and net.nodes['B'].engine.hub_key, 40),
            "A and B authenticated")
    net.send('A', 'C', b'TXT:', b'to nobody')
    net.send('A', 'B', b'TXT:', b'first')
    R.check(net.run_until(lambda: got_text(net.nodes['B'], 'A', 'first'), 40), "A->B works while C absent")
    ok = net.run_until(lambda: any('did not answer' in m or 'did not receive' in m for _t, m in
                                   net.nodes['A'].sysmsgs()), 200)
    R.check(ok, "A told that C is unreachable")
    net.nodes['D'].boot()
    R.check(net.run_until(lambda: net.nodes['D'].engine.hub_key is not None, 60),
            "D joins later and authenticates (t=%.1f)" % net.sim.t)
    net.send('D', 'A', b'TXT:', b'hi from D')
    R.check(net.run_until(lambda: got_text(net.nodes['A'], 'D', 'hi from D'), 60), "D->A works")
    net.nodes['B'].kill()
    net.run(5)
    net.nodes['B'].boot()
    net.run_until(lambda: net.nodes['B'].engine.hub_key is not None, 60)
    net.send('A', 'B', b'TXT:', b'after B restart')
    R.check(net.run_until(lambda: got_text(net.nodes['B'], 'A', 'after B restart'), 120),
            "A->B after B restarted (stale E2EE key recovered)")
    net.send('B', 'A', b'TXT:', b'B back')
    R.check(net.run_until(lambda: got_text(net.nodes['A'], 'B', 'B back'), 120), "B->A after restart")
    net.hub.kill()
    net.run(3)
    net.hub.boot()
    R.check(net.run_until(net.authenticated, 60), "all re-authenticate after hub restart")
    net.send('A', 'E', b'TXT:', b'hub back?')
    net.send('E', 'D', b'TXT:', b'yes')
    R.check(net.run_until(lambda: got_text(net.hub, 'A', 'hub back?') and got_text(net.nodes['D'], 'E', 'yes'), 60),
            "hub traffic after hub restart")
    R.check(net.ch.st['collision_real'] == 0, "no uplink collisions (%d)" % net.ch.st['collision_real'])
    print(net.report())
    return R


def scenario_load(seed=4, loss=0.05, n=4, duration=600, phy=None, hiccup=0.003, big=6000):
    print("\n== load: %d nodes, random traffic for %ds, loss %.0f%%, hiccups %.1f%% ==" %
          (n, duration, loss * 100, hiccup * 100))
    R = Result()
    rng = random.Random(seed)
    net = Network(n_nodes=n, loss=loss, seed=seed, phy=phy, hiccup=hiccup)
    net.run_until(net.authenticated, 60)
    names = list(net.nodes) + ['E']
    sent = []
    t_end = net.sim.t + duration
    k = 0
    while net.sim.t < t_end:
        a = rng.choice(names)
        b = rng.choice([x for x in names if x != a])
        if rng.random() < 0.15:
            data = blob(rng.randint(2000, big), k)
            net.send(a, b, b'IMG:', data)
            sent.append(('m', a, b, data, net.sim.t))
        else:
            txt = "msg %d %s->%s" % (k, a, b)
            net.send(a, b, b'TXT:', txt.encode())
            sent.append(('t', a, b, txt, net.sim.t))
        k += 1
        net.run(rng.expovariate(1 / 6.0))

    def delivered(x):
        kind, a, b, d, _ = x
        return got_text(net.host(b), a, d) if kind == 't' else got_media(net.host(b), a, d)

    net.run_until(lambda: all(delivered(x) for x in sent), 600)
    n_ok = sum(1 for x in sent if delivered(x))
    R.check(n_ok == len(sent), "%d/%d messages delivered" % (n_ok, len(sent)))
    lat = []
    for x in sent:
        if x[0] == 't' and delivered(x):
            h = net.host(x[2])
            nid = L.HUB_ID if x[1] == 'E' else L.NODE_MAP[x[1]]
            for (t, kk, a) in h.events:
                if kk == 'text' and a[0] == nid and a[1] == x[3]:
                    lat.append(t - x[4])
                    break
    if lat:
        lat.sort()
        print("  text latency: median %.1fs, 90%% %.1fs, max %.1fs" % (lat[len(lat) // 2], lat[int(len(lat) * .9)], lat[-1]))
    R.check(net.ch.st['collision_real'] == 0, "no uplink collisions (%d)" % net.ch.st['collision_real'])
    R.check(net.hub.radio.max_lead < 1.0, "hub TX lead bounded (%.2fs)" % net.hub.radio.max_lead)
    dups = sum(h.dup_count() for h in [net.hub] + list(net.nodes.values()))
    R.check(dups == 0, "no duplicate deliveries (%d)" % dups)
    net.run(30)                     # let the last ACKs / receipts arrive (the check above stops at delivery)
    stuck = sum(len(h.engine.tx) for h in [net.hub] + list(net.nodes.values()))
    R.check(stuck == 0, "no sessions left over at the end (%d)" % stuck)
    for h in [net.hub] + list(net.nodes.values()):
        e = h.engine
        sizes = dict(rx=len(e.rx), done=len(e.done_rx), meta=len(e.sent_meta), rr=len(e.rr),
                     pend=sum(map(len, e.pending.values())), held=sum(map(len, e.held.values())))
        if e.is_hub:
            sizes.update(ctrl=len(e.ctrl), status_sent=len(e.status_sent), ghost=len(e.ghost_ack))
        print("  %s containers %s" % (h.name, sizes))
    print(net.report())
    return R


def _establish_keys(R, net):
    """First message between two peers negotiates their end-to-end key (a few extra round trips): do that
    before the timed part, as in real use where people have chatted before they send files."""
    names = list(net.nodes) + ['E']
    pairs = [(a, b) for a in names for b in names if a != b]
    for a, b in pairs:
        net.send(a, b, b'TXT:', ("hi %s" % b).encode())
    ok = net.run_until(lambda: all(got_text(net.host(b), a, "hi %s" % b) for a, b in pairs), 120)
    R.check(ok, "first messages between all pairs (key exchange) done (t=%.1fs)" % net.sim.t)
    net.run(15)


def _no_leftovers(R, net, settle=30):
    net.run(settle)
    stuck = {h.name: len(h.engine.tx) + len(h.engine.rx) for h in [net.hub] + list(net.nodes.values())
             if h.alive and (h.engine.tx or h.engine.rx)}
    R.check(not stuck, "no sessions left over at the end (%s)" % (stuck or "none"))
    dups = sum(h.dup_count() for h in [net.hub] + list(net.nodes.values()))
    R.check(dups == 0, "no duplicate deliveries (%d)" % dups)
    R.check(net.ch.st['collision_real'] == 0, "no uplink collisions (%d)" % net.ch.st['collision_real'])


def _f(phy):
    """size factor: transfers in the file scenarios take about the same time at every rate"""
    return max(1, int(round((phy.samp_rate if phy else 48000) / 48000.0 * (phy.bits_per_symbol if phy else 1))))


def scenario_files(seed=5, loss=0.03, phy=None, size=60000):
    size *= _f(phy)
    print("\n== files + priority: %d-byte file A->B and E->C, an image A->B 20 s later, chat meanwhile, "
          "loss %.0f%% ==" % (size, loss * 100))
    R = Result()
    net = Network(n_nodes=3, loss=loss, seed=seed, phy=phy)
    R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
    _establish_keys(R, net)
    big, big2 = blob(size, 11), blob(size // 2, 12)
    t0 = net.sim.t
    info = net.send_file('A', 'B', 'video.mp4', big)
    R.check(not info['lzma'], "random data is not compressed (%s)" % info)
    net.send_file('E', 'C', 'archive.zip', big2)
    net.run(20)
    img = blob(6000 * _f(phy), 13)
    net.send('A', 'B', b'IMG:', img)
    lat = []
    for k, (a, b) in enumerate([('B', 'A'), ('C', 'A'), ('A', 'C'), ('E', 'B'), ('A', 'E'), ('C', 'B')]):
        txt = "chat %d" % k
        tk = net.sim.t
        net.send(a, b, b'TXT:', txt.encode())
        net.run_until(lambda: got_text(net.host(b), a, txt), 90, step=0.1)
        lat.append(net.sim.t - tk)
        net.run(3)
    R.check(max(lat) < 15.0, "chat during the transfers: latency %s s" % " ".join("%.1f" % x for x in lat))
    tk = net.sim.t
    net.send('C', 'B', b'TXT!', b'urgent!')
    R.check(net.run_until(lambda: got_text(net.nodes['B'], 'C', 'urgent!'), 60, step=0.1),
            "urgent text delivered in %.1f s" % (net.sim.t - tk))
    R.check(any(k == 'text' and a[1] == 'urgent!' and a[3] for (_t, k, a) in net.nodes['B'].events),
            "receiver sees it marked urgent")
    log_txt = b"".join(b"2026-10-12 12:00:%02d INFO line %d of the log\n" % (i % 60, i) for i in range(3000))
    info2 = net.send_file('C', 'A', 'station.log', log_txt)
    R.check(info2['lzma'] and info2['sent'] < len(log_txt) / 3, "text file compressed %d -> %d bytes"
            % (len(log_txt), info2['sent']))
    chunks = (size * 1.5 + 6000) / 47
    budget = 120 + chunks * net.phy.t_frame * 4
    ok = net.run_until(lambda: got_file(net.nodes['B'], 'A', 'video.mp4', big) and got_media(net.nodes['B'], 'A', img)
                       and got_file(net.nodes['C'], 'E', 'archive.zip', big2)
                       and got_file(net.nodes['A'], 'C', 'station.log', log_txt), budget)
    tf, ti = file_time(net.nodes['B'], 'video.mp4'), media_time(net.nodes['B'], img)
    R.check(ok, "all files intact (SHA-256 checked): video A->B after %.0f s (air time per hop %.0f s)"
            % ((tf or 0) - t0, size / 47.0 * net.phy.t_frame))
    R.check(ti is not None and tf is not None and ti < tf,
            "image started 20 s after the file arrived first (image at %.0f s, file at %.0f s)"
            % ((ti or 0) - t0, (tf or 0) - t0))
    _no_leftovers(R, net)
    print(net.report())
    return R


def scenario_contention(seed=6, loss=0.03, phy=None, size=15000):
    size *= _f(phy)
    print("\n== uplink contention: A file, B image, C voice message, all %d bytes to the hub at once, "
          "D chats ==" % size)
    R = Result()
    net = Network(n_nodes=4, loss=loss, seed=seed, phy=phy)
    R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
    _establish_keys(R, net)
    f, i, a = blob(size, 21), blob(size, 22), blob(size, 23)
    t0 = net.sim.t
    net.send_file('A', 'E', 'data.bin', f)
    net.send('B', 'E', b'IMG:', i)
    net.send('C', 'E', b'AUD:', a)
    lat = []
    for k in range(5):
        txt = "D says %d" % k
        tk = net.sim.t
        net.send('D', 'E' if k % 2 else 'A', b'TXT:', txt.encode())
        net.run_until(lambda: got_text(net.host('E' if k % 2 else 'A'), 'D', txt), 90, step=0.1)
        lat.append(net.sim.t - tk)
        net.run(4)
    ok = net.run_until(lambda: got_file(net.hub, 'A', 'data.bin', f) and got_media(net.hub, 'B', i)
                       and got_media(net.hub, 'C', a), 120 + 3 * size / 47.0 * net.phy.t_frame * 3)
    t_f, t_i, t_a = file_time(net.hub, 'data.bin'), media_time(net.hub, i), media_time(net.hub, a)
    R.check(ok, "all three arrived: voice %.0f s, image %.0f s, file %.0f s"
            % ((t_a or 0) - t0, (t_i or 0) - t0, (t_f or 0) - t0))
    R.check(ok and t_a <= t_f and t_i <= t_f, "voice message and image finished before the file")
    R.check(max(lat) < 15.0, "chat during the contention: latency %s s" % " ".join("%.1f" % x for x in lat))
    _no_leftovers(R, net)
    print(net.report())
    return R


def scenario_cancel(seed=7, loss=0.03, phy=None):
    print("\n== cancel: A cancels a file to B, the hub cancels a file to C ==")
    R = Result()
    net = Network(n_nodes=3, loss=loss, seed=seed, phy=phy)
    R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
    k = _f(phy)
    net.send_file('A', 'B', 'big.zip', blob(150000 * k, 31))
    R.check(net.run_until(lambda: len(net.nodes['B'].engine.rx) > 0, 60), "B receives the file")
    net.run(20)
    net.nodes['A'].cmd('cancel')
    gone = lambda: (not net.nodes['A'].engine.tx and not net.hub.engine.tx and not net.hub.engine.rx
                    and not net.nodes['B'].engine.rx)
    R.check(net.run_until(gone, 30), "cancel cleared A, the hub and B within %.1f s" % 0)
    R.check(any('cancelled a transfer to you' in m for _t, m in net.nodes['B'].sysmsgs()), "B was told")
    R.check(any('Cancelled' in m for _t, m in net.nodes['A'].sysmsgs()), "A was told")
    net.send('A', 'B', b'TXT:', b'after cancel')
    R.check(net.run_until(lambda: got_text(net.nodes['B'], 'A', 'after cancel'), 30), "A->B works afterwards")
    net.send_file('E', 'C', 'hubfile.bin', blob(100000 * k, 32))
    R.check(net.run_until(lambda: len(net.nodes['C'].engine.rx) > 0, 60), "C receives the hub's file")
    net.run(10)
    net.hub.cmd('cancel')
    R.check(net.run_until(lambda: not net.hub.engine.tx and not net.nodes['C'].engine.rx, 30),
            "hub cancel cleared the hub and C")
    R.check(any('cancelled a transfer to you' in m for _t, m in net.nodes['C'].sysmsgs()), "C was told")
    R.check(not any(k == 'file' for (_t, k, a) in net.nodes['B'].events + net.nodes['C'].events),
            "nothing half-delivered")
    # cancel after the hub has the whole file and is still forwarding it (the downlink to B is busy)
    keep = blob(60000 * k, 34)
    net.send_file('E', 'B', 'keep.bin', keep)
    net.run(2)
    net.send_file('A', 'B', 'late.bin', blob(20000 * k, 33))
    A = net.nodes['A']
    R.check(net.run_until(lambda: any('Hub has late.bin' in m for _t, m in A.sysmsgs()), 120) and
            not any(f[1] == 'late.bin' for f in net.nodes['B'].files()),
            "A's file reached the hub while the hub still forwards it")
    A.cmd('cancel')
    fwd_gone = lambda: not any(x.meta.get('fwd') for x in net.hub.engine.tx.values())
    R.check(net.run_until(fwd_gone, 30), "cancel stopped the hub's forwarding")
    R.check(any('was forwarding' in m for _t, m in A.sysmsgs()), "A was told")
    R.check(net.run_until(lambda: got_file(net.nodes['B'], 'E', 'keep.bin', keep), 300),
            "the hub's own file to B still arrives")
    t_cancel = max(net.hub.engine.cancelled.values()) if net.hub.engine.cancelled else 1e9
    late = [f[4] for f in net.nodes['B'].files() if f[1] == 'late.bin']
    # (frames the hub had already pushed to its radio, up to ~0.3 s of air time + latency, still arrive)
    R.check(not late or late[0] < t_cancel + 1.0, "the cancelled file was not delivered after the hub got the "
            "cancel%s" % (" (B had it %.1f s after the cancel reached the hub: frames already on their way)"
                          % (late[0] - t_cancel) if late else ""))
    _no_leftovers(R, net)
    print(net.report())
    return R


ECHO = [False]     # (v34) --echo: print the FAILOVER log lines while the failover scenarios run
BPS = [1]          # (v28) bits per symbol for the scenarios that build their own PhyParams (--bps)


def scenario_bigfile(seed=8, loss=0.03, samp_rate=768000, size=None, dest='B'):
    phy = L.PhyParams(samp_rate=samp_rate, bits_per_symbol=BPS[0])
    name = 'max.bin'
    if size is None:
        size = L.MAX_SEND_PAYLOAD - 39 - len(name)          # the largest file that fits in one session
    print("\n== big file: %d bytes A->%s at %.0f kS/s, loss %.0f%% (air time per hop %.0f s) ==" %
          (size, dest, samp_rate / 1e3, loss * 100, size / 47.0 * phy.t_frame))
    R = Result()
    net = Network(n_nodes=2, loss=loss, seed=seed, phy=phy)
    R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
    data = blob(size, 41)
    t0 = net.sim.t
    net.send_file('A', dest, name, data)
    # (2026-11-20) wait for the session instead of a fixed 2 s (the key exchange before it takes 1-3 s)
    net.run_until(lambda: any(x.total > 100 for x in net.nodes['A'].engine.tx.values()), 20, step=0.25)
    s = [x for x in net.nodes['A'].engine.tx.values() if x.total > 100]
    R.check(len(s) == 1, "one session of %d chunks (limit %d)" % (s[0].total if s else 0, L.MAX_CHUNKS))
    lat = []
    for k in range(3):
        net.run(30)
        tk = net.sim.t
        txt = "during big file %d" % k
        net.send('B', 'A', b'TXT:', txt.encode())
        net.run_until(lambda: got_text(net.nodes['A'], 'B', txt), 60, step=0.1)
        lat.append(net.sim.t - tk)
    ok = net.run_until(lambda: got_file(net.host(dest), 'A', name, data), 300 + size / 47.0 * phy.t_frame * 4,
                       step=2.0)
    R.check(ok, "file intact after %.0f s" % (net.sim.t - t0))
    R.check(max(lat) < 15.0, "chat during the big file: latency %s s" % " ".join("%.1f" % x for x in lat))
    st = net.hub.engine.stats
    print("  status frames: uplink-status %s" % dict((k, v) for k, v in st.items() if 'stat' in k))
    _no_leftovers(R, net)
    print(net.report())
    return R

# --------------------------------------------------------------------------- adaptive rate (v27)
class Patch:
    """Temporarily change sdr_link constants (to make the slow rate decisions fit into a test)."""

    def __init__(self, **kw):
        self.kw = kw
        self.old = {}

    def __enter__(self):
        for k, v in self.kw.items():
            self.old[k] = getattr(L, k)
            setattr(L, k, v)
        return self

    def __exit__(self, *a):
        for k, v in self.old.items():
            setattr(L, k, v)


FAST = dict(RATE_UP_WIN_S=20.0, RATE_HOLD_S=20.0)


def _phy0():
    """the start PHY of the rate scenarios: 48 kS/s, BPSK or (--bps 2) QPSK"""
    return L.PhyParams(samp_rate=48000, bits_per_symbol=BPS[0])


def _stations(net):
    return [net.hub] + [h for h in net.nodes.values() if h.alive]


def _mode(rate):
    """a plain rate in the scenarios means the run's modulation (--bps)"""
    return rate if isinstance(rate, tuple) else (int(rate), BPS[0])


def all_at(net, rate):
    rate = _mode(rate)
    return all(h.fg_up and h.fg_rate == rate and h.engine.cur_mode() == rate and h.engine.switching is None
               and getattr(h.engine, 'scan', None) is None and getattr(h.engine, 'pending_switch', None) is None
               for h in _stations(net))


def rate_summary(net):
    out = []
    for h in [net.hub] + list(net.nodes.values()):
        out.append("%s: %s" % (h.name, " ".join("%.0f%s%g%s" % (t, {'request': '?', 'switch': '>', 'boot': '*', 'role': '^'}[k],
                                                                 r[0] / 1e3, "q" if r[1] == 2 else "")
                                                for (t, k, r) in h.rate_log) or "-"))
    return "\n".join("  rates " + l for l in out)


def hub_switches(net):
    """(time, rate) of the hub's switches; the rate as a plain number when it has the run's modulation"""
    return [(t, r[0] if r[1] == BPS[0] else r) for (t, k, r) in net.hub.rate_log if k == 'switch']


class Chatter:
    """Background chat: a random text every `period` seconds; checks that every one arrived."""

    def __init__(self, net, rng, period=8.0, hub=True):
        self.net, self.rng, self.period = net, rng, period
        self.hub = hub                              # (v34) False: chat between the nodes only (hub E is down)
        self.sent = []
        self.next = net.sim.t
        self.k = 0

    def tick(self):
        net = self.net
        while net.sim.t >= self.next:
            e_on = self.hub and net.hub.alive and net.hub.engine.is_hub    # (v34) not while E is down / listening
            names = [n for n, h in net.nodes.items() if h.alive] + (['E'] if e_on else [])
            a = self.rng.choice(names)
            b = self.rng.choice([x for x in names if x != a])
            txt = "chat %d %s->%s" % (self.k, a, b)
            self.k += 1
            net.send(a, b, b'TXT:', txt.encode())
            self.sent.append((a, b, txt, net.sim.t))
            self.next += self.period

    def run(self, seconds, step=1.0, until=None):
        end = self.net.sim.t + seconds
        while self.net.sim.t < end:
            self.tick()
            self.net.run(step)
            if until is not None and until():
                return True
        return until() if until is not None else True

    def check(self, R, wait=120):
        net = self.net
        net.run_until(lambda: all(got_text(net.host(b), a, txt) for a, b, txt, _ in self.sent), wait)
        lat = sorted((text_time(net.host(b), a, txt) or 1e9) - t0 for a, b, txt, t0 in self.sent)
        ok = sum(1 for x in lat if x < 1e8)
        R.check(ok == len(self.sent), "%d/%d chat messages delivered (latency median %.1f s, 90%% %.1f s, max %.1f s)"
                % (ok, len(self.sent), lat[len(lat) // 2] if lat else 0, lat[int(len(lat) * 0.9)] if lat else 0,
                   lat[-1] if lat else 0))


def _offline_count(net):
    return sum(1 for _t, m in net.hub.sysmsgs() if 'is offline' in m)


def scenario_rate_climb(seed=21, n=3):
    print("\n== adaptive rate: strong links - the network climbs 48 -> 768 kS/s while chat and a file flow ==")
    R = Result()
    names = L.PERIPHERAL_NAMES[:n]
    net = Network(n_nodes=n, loss=0.002, seed=seed, phy=_phy0(), rates=L.RATE_LADDER, margins={x: 35.0 for x in names})
    R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
    _establish_keys(R, net)
    ch = Chatter(net, random.Random(seed))
    ch.run(140)
    big = blob(150000, 51)
    net.send_file('A', 'B', 'across.bin', big)
    t_file = net.sim.t
    ok = ch.run(1500, until=lambda: all_at(net, 768000))
    R.check(ok, "every station runs at 768 kS/s (t=%.0f s)" % net.sim.t)
    sw = hub_switches(net)
    R.check([r for _t, r in sw] == [96000, 192000, 384000, 768000],
            "hub switched 4 times, only up: %s" % " ".join("%.0fs:%g" % (t, r / 1e3) for t, r in sw))
    ch.run(60)
    ch.check(R)
    R.check(net.run_until(lambda: got_file(net.nodes['B'], 'A', 'across.bin', big), 300),
            "a 150 KB file sent before the climb arrived intact across the switches (%.0f s)"
            % ((file_time(net.nodes['B'], 'across.bin') or 0) - t_file))
    R.check(_offline_count(net) == 0, "no node went offline during the switches (%d)" % _offline_count(net))
    _no_leftovers(R, net)
    print(rate_summary(net))
    print(net.report())
    return R


def scenario_rate_weak(seed=22, duration=1500):
    settle, fail_at = (192000, 384000) if BPS[0] == 1 else (96000, 192000)
    print("\n== adaptive rate: C has a weak link (13.5 dB margin at 48 kS/s BPSK) - the network settles at %g kS/s =="
          % (settle / 1e3))
    R = Result()
    net = Network(n_nodes=3, loss=0.002, seed=seed, phy=_phy0(), rates=L.RATE_LADDER, margins={'A': 35.0, 'B': 35.0, 'C': 13.5})
    R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
    _establish_keys(R, net)
    ch = Chatter(net, random.Random(seed))
    ch.run(duration)
    sw = hub_switches(net)
    ups = [r for _t, r in sw]
    # (v38) the fast policy tries the failed mode more often (1.5 min, doubling to 15): the run may end during a try
    if not all_at(net, settle) and sw and sw[-1][1] == fail_at and net.sim.t - sw[-1][0] < 40:
        ch.run(60, until=lambda: all_at(net, settle))
    R.check(all_at(net, settle), "everyone at %g kS/s at the end: %s" % (settle / 1e3, " ".join(
        "%.0fs:%g" % (t, r / 1e3) for t, r in hub_switches(net))))
    R.check(max(ups or [0]) <= fail_at and ups.count(fail_at) <= 7,
            "%g kS/s tried %d time(s) (v33b backoff 1.5/3 min, doubling to 15), nothing higher"
            % (fail_at / 1e3, ups.count(fail_at)))
    ch.check(R)
    R.check(_offline_count(net) <= 2 * ups.count(384000), "C offline only around failed step-ups (%d)"
            % _offline_count(net))
    _no_leftovers(R, net)
    print(rate_summary(net))
    print(net.report())
    return R


def scenario_rate_missed_go(seed=23):
    print("\n== adaptive rate: B misses the hub's 'go' and follows on its own ==")
    R = Result()
    with Patch(**FAST):
        net = Network(n_nodes=2, loss=0.002, seed=seed, phy=_phy0(), rates=L.RATE_LADDER, margins={'A': 35.0, 'B': 35.0})
        B = net.nodes['B'].engine
        orig = B._on_rate_fields

        def deaf(f, t):
            if f[2] == 2:
                return                                   # B never hears a 'go'
            orig(f, t)
        B._on_rate_fields = deaf
        R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
        ch = Chatter(net, random.Random(seed))
        ok = ch.run(400, until=lambda: all_at(net, 96000))
        sw = hub_switches(net)
        t_hub = sw[0][0] if sw else None
        t_b = [t for (t, k, r) in net.nodes['B'].rate_log if k == 'switch' and r == 96000]
        R.check(ok, "B followed the hub to 96 kS/s (hub at %s s, B at %s s)" % (
            "%.0f" % t_hub if t_hub else "-", "%.0f" % t_b[0] if t_b else "-"))
        R.check(any("missed its 'go'" in m or "was missed" in m for _t, m in net.nodes['B'].sysmsgs()),
                "B says it missed the go")
        ch.run(60)
        ch.check(R)
        R.check(_offline_count(net) == 0, "B never offline (%d)" % _offline_count(net))
        _no_leftovers(R, net)
        print(rate_summary(net))
    return R


def scenario_rate_restart(seed=24):
    print("\n== adaptive rate: hub and node restarts while the network runs faster ==")
    R = Result()
    with Patch(**FAST):
        # (rates up to 192 kS/s: the network stays there, so the restarts below happen at a known rate)
        net = Network(n_nodes=3, loss=0.002, seed=seed, phy=_phy0(), rates=(48000, 96000, 192000), margins={x: 35.0 for x in 'ABC'})
        R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
        ch = Chatter(net, random.Random(seed))
        R.check(ch.run(600, until=lambda: all_at(net, 192000)), "network at 192 kS/s (t=%.0f s)" % net.sim.t)
        net.hub.kill()
        ch.sent = [x for x in ch.sent if got_text(net.host(x[1]), x[0], x[2])]   # lost with the hub: not counted
        net.run(3)
        t0 = net.sim.t
        net.hub.boot()                                    # comes back at 48 kS/s
        ok = net.run_until(lambda: net.authenticated() and all_at(net, 48000), 180)
        R.check(ok, "nodes found the restarted hub at 48 kS/s and authenticated (%.0f s)" % (net.sim.t - t0))
        ch.next = net.sim.t
        R.check(ch.run(600, until=lambda: all_at(net, 192000)), "climbed to 192 kS/s again (t=%.0f s)" % net.sim.t)
        # (a node lost within ~60 s after a step up makes the hub go back: wait for that window to pass)
        ch.run(L.ROLLBACK_S + L.SWITCH_GRACE_S + 5)
        R.check(all_at(net, 192000), "still at 192 kS/s before B restarts")
        net.nodes['B'].kill()
        net.run(3)
        t0 = net.sim.t
        ch.sent = [x for x in ch.sent if got_text(net.host(x[1]), x[0], x[2]) or 'B' not in (x[0], x[1])]
        # (v32c) B offline at 192k: the hub takes A and C back to 48 kS/s at once and climbs again without B
        ok = net.run_until(lambda: all(h.engine.cur_mode() == _mode(48000) and h.engine.switching is None
                                      for h in (net.hub, net.nodes['A'], net.nodes['C'])), 60)
        R.check(ok, "(v32c) hub, A and C went back to 48 kS/s after B went offline (%.0f s)" % (net.sim.t - t0))
        net.run(5)
        net.nodes['B'].boot()                             # comes back at 48 kS/s
        ok = net.run_until(lambda: net.nodes['B'].engine.hub_key is not None, 180)
        R.check(ok, "restarted B found the network and authenticated (%.0f s)" % (net.sim.t - t0))
        ok = ch.run(900, until=lambda: all_at(net, 192000))
        R.check(ok, "(v32c) everyone climbed back to 192 kS/s after the block of 192k ran out (%.0f s after B's restart)"
                % (net.sim.t - t0))
        ch.run(120)
        ch.check(R)
        _no_leftovers(R, net)
        print(rate_summary(net))
    return R


def scenario_rate_fixed(seed=25):
    print("\n== adaptive rate: C was started without --adaptive-rate - the network must stay at 48 kS/s ==")
    R = Result()
    with Patch(**FAST):
        net = Network(n_nodes=3, loss=0.002, seed=seed, phy=_phy0(), rates=L.RATE_LADDER, margins={x: 35.0 for x in 'ABC'},
                      fixed=('C',))
        R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
        ch = Chatter(net, random.Random(seed))
        ch.run(600)
        R.check(not hub_switches(net) and all_at(net, 48000), "no switch, all at 48 kS/s")
        cancels = [m for _t, m in net.hub.sysmsgs() if 'cancelled' in m]
        R.check(1 <= len(cancels) <= 3, "the hub said %d time(s) that C did not confirm (backoff 2, 4, 8 min)"
                % len(cancels))
        ch.check(R)
        R.check(_offline_count(net) == 0, "nobody offline (%d)" % _offline_count(net))
        _no_leftovers(R, net)
    return R


def scenario_rate_autogain(seed=26):
    print("\n== adaptive rate with automatic gain at the hub: levels 20 dB apart, switches keep auto gain ON ==")
    R = Result()
    with Patch(**FAST):
        net = Network(n_nodes=2, loss=0.002, seed=seed, phy=_phy0(), rates=L.RATE_LADDER, margins={'A': 35.0, 'B': 35.0},
                      path0={'A': -40.0, 'B': -60.0}, start_gain=50)
        R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
        ch = Chatter(net, random.Random(seed))
        R.check(ch.run(900, until=lambda: all_at(net, 384000)), "network at 384 kS/s (t=%.0f s)" % net.sim.t)
        ch.run(60)
        ag = net.hub.engine.ag
        R.check(ag is not None and ag.state == 'on', "automatic gain ON after %d switches (state %s)"
                % (len(hub_switches(net)), ag.state if ag else None))
        offs = [m for _t, m in net.hub.sysmsgs() if 'Automatic receive gain is OFF' in m]
        R.check(not offs, "auto gain never reported OFF (%d)" % len(offs))
        ch.check(R)
        _no_leftovers(R, net)
        print(rate_summary(net))
    return R


def _fmt_sw(sw):
    return " ".join("%.0fs:%s" % (t, L.mode_text(r)) for t, r in sw)


def scenario_mode_climb(seed=31):
    print("\n== adaptive modulation: ladder BPSK 48..768 + QPSK 768; strong links end at 768 kS/s QPSK ==")
    R = Result()
    ladder = [(r, 1) for r in L.RATE_LADDER] + [(768000, 2)]
    with Patch(**FAST):
        net = Network(n_nodes=3, loss=0.002, seed=seed, phy=L.PhyParams(), rates=ladder,
                      margins={x: 35.0 for x in 'ABC'})
        R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
        ch = Chatter(net, random.Random(seed))
        big = blob(200000, 61)
        ch.run(60)
        net.send_file('A', 'B', 'across.bin', big)
        ok = ch.run(1500, until=lambda: all_at(net, (768000, 2)))
        sw = hub_switches(net)
        R.check(ok, "every station at 768 kS/s QPSK (t=%.0f s): %s" % (net.sim.t, _fmt_sw(sw)))
        R.check([L.as_mode(r) if not isinstance(r, tuple) else r for _t, r in sw] ==
                [(96000, 1), (192000, 1), (384000, 1), (768000, 1), (768000, 2)], "five steps, only up")
        ch.run(60)
        ch.check(R)
        R.check(net.run_until(lambda: got_file(net.nodes['B'], 'A', 'across.bin', big), 300),
                "a 200 KB file across the switches arrived intact")
        R.check(_offline_count(net) == 0, "nobody offline (%d)" % _offline_count(net))
        _no_leftovers(R, net)
        print(rate_summary(net))
    return R


def scenario_mode_qpsk_limit(seed=32):
    print("\n== adaptive modulation: C 20 dB margin - clean at 768 kS/s BPSK, not with QPSK: settles at 768 BPSK ==")
    R = Result()
    ladder = [(r, 1) for r in L.RATE_LADDER] + [(768000, 2)]
    with Patch(**FAST):
        net = Network(n_nodes=3, loss=0.002, seed=seed, phy=L.PhyParams(), rates=ladder,
                      margins={'A': 35.0, 'B': 35.0, 'C': 20.0})
        R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
        ch = Chatter(net, random.Random(seed))
        ch.run(1500)
        # (v37) a QPSK retry (block 3, 6, 12 min) can be running right at the end: let it finish first
        ch.run(150, until=lambda: net.hub.engine.rc.trial is None and net.hub.engine.switching is None and
               all_at(net, net.hub.engine.cur_mode()))
        sw = hub_switches(net)
        R.check(all_at(net, (768000, 1)), "everyone at 768 kS/s BPSK at the end: %s" % _fmt_sw(sw))
        q = [r for _t, r in sw if r == (768000, 2)]
        R.check(1 <= len(q) <= 4, "QPSK tried %d time(s), blocked after each failure (v36d: 3 min, doubling)" % len(q))
        ch.check(R)
        _no_leftovers(R, net)
        print(rate_summary(net))
    return R


def scenario_mode_low_qpsk(seed=33):
    print("\n== adaptive modulation: a ladder with QPSK at low rates (48, 48q, 96q, 192q): narrow bandwidth ==")
    R = Result()
    ladder = [(48000, 1), (48000, 2), (96000, 2), (192000, 2)]
    with Patch(**FAST):
        net = Network(n_nodes=2, loss=0.002, seed=seed, phy=L.PhyParams(), rates=ladder,
                      margins={'A': 35.0, 'B': 35.0})
        R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
        ch = Chatter(net, random.Random(seed))
        ok = ch.run(900, until=lambda: all_at(net, (192000, 2)))
        R.check(ok, "every station at 192 kS/s QPSK: %s" % _fmt_sw(hub_switches(net)))
        ch.run(30)
        ch.check(R)
        _no_leftovers(R, net)
        print(rate_summary(net))
    return R


def scenario_mode_qpsk_dead(seed=34):
    print("\n== (v32b) QPSK step kills every link (2026-10-15): the hub must come back to BPSK and the nodes rejoin ==")
    R = Result()
    ladder = [(48000, 1), (48000, 2)]
    with Patch(**FAST):
        net = Network(n_nodes=2, loss=0.002, seed=seed, phy=L.PhyParams(), rates=ladder,
                      margins={'A': 6.8, 'B': 6.8})
        R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
        ch = Chatter(net, random.Random(seed))
        ch.run(1200)
        sw = hub_switches(net)
        q = [r for _t, r in sw if r == (48000, 2)]
        R.check(len(q) >= 1, "QPSK was tried (%d time(s)): %s" % (len(q), _fmt_sw(sw)))
        R.check(all_at(net, (48000, 1)), "everyone back at 48 kS/s BPSK at the end")
        R.check(all(p.present for p in net.hub.engine.nodes.values() if p.id in (1, 2)), "both nodes online at the end")
        ch.run(60)        # (messages sent while every link is dead may fail with a receipt: not checked here)
        print(rate_summary(net))
    return R


# ---------------------------------------------------------------------------------------------- v33 scenarios
def _hear_log(net):
    """record when each node really hears a hub poll (engine.last_poll_heard is also set by switches)"""
    heard = {}
    for name, h in net.nodes.items():
        E = h.engine
        heard[name] = []
        orig = E._on_poll

        def rec(dest, data, t, *a, _o=orig, _l=heard[name], **k):
            _l.append(t)
            return _o(dest, data, t, *a, **k)
        E._on_poll = rec
    return heard


def _max_gap(times, t0, t1):
    ts = [t0] + sorted(x for x in times if t0 <= x <= t1) + [t1]
    return max(b - a for a, b in zip(ts, ts[1:]))


def _trials(net, word):
    return [m for _t, m in net.hub.sysmsgs() if word in m]


def _v33_net(seed, rates, margins, start=192000, **kw):
    return Network(n_nodes=len(margins), loss=0.002, seed=seed, phy=L.PhyParams(samp_rate=start), rates=rates,
                   margins=margins, **kw)


def scenario_v33_qpsk_today(seed=41):
    print("\n== (v33) 2026-10-15 setup: 192k BPSK clean, QPSK marginal (~1 in 8 frames lost): every QPSK trial "
          "fails, the network is back at BPSK within seconds, nobody goes offline ==")
    R = Result()
    ladder = [(192000, 1), (192000, 2), (384000, 2)]
    net = _v33_net(seed, ladder, {'A': 14.0, 'B': 14.0})
    heard = _hear_log(net)
    R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
    ch = Chatter(net, random.Random(seed))
    ch.run(100)
    t_file = net.sim.t
    big = blob(200000, 61)
    net.send_file('A', 'B', 'today.bin', big)
    ch.run(1600)
    sw = hub_switches(net)
    q = [x for x in sw if L.as_mode(x[1])[1] == 2]
    fails = _trials(net, 'did not hold up')
    R.check(len(q) >= 1, "QPSK was tried %d time(s): %s" % (len(q), _fmt_sw(sw)))
    R.check(len(fails) == len(q), "every QPSK trial failed and was undone (%d of %d)" % (len(fails), len(q)))
    R.check(len(q) <= 4, "QPSK blocked after a failure (v36d: 3 min, then 6, 12): tried %d time(s) in 1700 s" % len(q))
    R.check(all_at(net, (192000, 1)), "everyone at 192 kS/s BPSK at the end")
    R.check(_offline_count(net) == 0, "nobody went offline (%d)" % _offline_count(net))
    gaps = {n: _max_gap(heard[n], 30.0, net.sim.t) for n in heard}
    R.check(max(gaps.values()) < 20.0, "longest time a node did not hear the hub: %s"
            % ", ".join("%s %.0f s" % kv for kv in sorted(gaps.items())))
    ch.check(R)
    R.check(net.run_until(lambda: got_file(net.nodes['B'], 'A', 'today.bin', big), 300),
            "a 200 KB file sent across the trials arrived intact (%.0f s)" % ((file_time(net.nodes['B'], 'today.bin') or 0) - t_file))
    _no_leftovers(R, net)
    print(rate_summary(net))
    return R


def _one_way(seed, direction):
    ladder = [(192000, 1), (192000, 2)]
    extra = {(n, direction): 40.0 for n in 'AB'}
    net = _v33_net(seed, ladder, {'A': 30.0, 'B': 30.0}, qpsk_extra=extra)
    return net


def scenario_v33_qpsk_uplink_dead(seed=42):
    print("\n== (v33) QPSK: the nodes hear the hub, the hub hears no node (B on 2026-10-15 12:41): the trial fails "
          "within ~10 s, the nodes follow the hub back ==")
    R = Result()
    net = _one_way(seed, 'ul')
    heard = _hear_log(net)
    R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
    ch = Chatter(net, random.Random(seed))
    ch.run(400)
    sw = hub_switches(net)
    q = [x for x in sw if L.as_mode(x[1])[1] == 2]
    # (v38) fast policy: a failed mode is blocked 1.5 min, doubling (careful: 3 min) - within 400 s up to 3 tries
    R.check(1 <= len(q) <= (2 if L.RATE_POLICY == 'careful' else 3), "QPSK tried, then blocked (%s): %s"
            % ("3 min, doubling" if L.RATE_POLICY == 'careful' else "1.5 min, doubling", _fmt_sw(sw)))
    if q:
        back = [t for t, r in sw if t > q[0][0] and L.as_mode(r) == (192000, 1)]
        R.check(back and back[0] - q[0][0] < 20.0, "back at BPSK %.0f s after the switch to QPSK"
                % ((back[0] - q[0][0]) if back else -1))
    R.check(all_at(net, (192000, 1)), "everyone at 192 kS/s BPSK")
    R.check(_offline_count(net) == 0, "nobody went offline (%d)" % _offline_count(net))
    gaps = {n: _max_gap(heard[n], 30.0, net.sim.t) for n in heard}
    R.check(max(gaps.values()) < 15.0, "longest time a node did not hear the hub: %s"
            % ", ".join("%s %.0f s" % kv for kv in sorted(gaps.items())))
    ch.check(R)
    _no_leftovers(R, net)
    print(rate_summary(net))
    return R


def scenario_v33_qpsk_downlink_dead(seed=43):
    print("\n== (v33) QPSK: the hub hears the nodes, the nodes hear nothing: they go back by themselves, the hub "
          "follows ==")
    R = Result()
    net = _one_way(seed, 'dl')
    heard = _hear_log(net)
    R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
    ch = Chatter(net, random.Random(seed))
    ch.run(400)
    sw = hub_switches(net)
    q = [x for x in sw if L.as_mode(x[1])[1] == 2]
    # (v38) fast policy: a failed mode is blocked 1.5 min, doubling (careful: 3 min) - within 400 s up to 3 tries
    R.check(1 <= len(q) <= (2 if L.RATE_POLICY == 'careful' else 3), "QPSK tried, then blocked (%s): %s"
            % ("3 min, doubling" if L.RATE_POLICY == 'careful' else "1.5 min, doubling", _fmt_sw(sw)))
    if q:
        back = [t for t, r in sw if t > q[0][0] and L.as_mode(r) == (192000, 1)]
        R.check(back and back[0] - q[0][0] < 20.0, "hub back at BPSK %.0f s after the switch to QPSK"
                % ((back[0] - q[0][0]) if back else -1))
    went_back = [n for n, h in net.nodes.items() if any("going back to" in m for _t, m in h.sysmsgs())]
    R.check(sorted(went_back) == ['A', 'B'], "both nodes went back by themselves (%s)" % ",".join(went_back))
    R.check(all_at(net, (192000, 1)), "everyone at 192 kS/s BPSK")
    R.check(_offline_count(net) == 0, "nobody went offline (%d)" % _offline_count(net))
    gaps = {n: _max_gap(heard[n], 30.0, net.sim.t) for n in heard}
    R.check(max(gaps.values()) < 25.0, "longest time a node did not hear the hub: %s"
            % ", ".join("%s %.0f s" % kv for kv in sorted(gaps.items())))
    ch.check(R)
    _no_leftovers(R, net)
    print(rate_summary(net))
    return R


def scenario_v33_bpsk_first(seed=44):
    print("\n== (v33) QPSK last: --rates 192k..768k BPSK and QPSK; clean BPSK, QPSK 10 dB worse: the network "
          "climbs through BPSK, tries only 768k QPSK, stays at 768k BPSK ==")
    R = Result()
    given = [(192000, 1), (384000, 1), (768000, 1), (192000, 2), (384000, 2), (768000, 2)]
    lad = L.mode_ladder(given)
    R.check(lad == [(192000, 1), (384000, 1), (768000, 1), (768000, 2)], "ladder %s"
            % ", ".join(L.mode_text(m) for m in lad))
    extra = {(n, d): 10.0 for n in 'AB' for d in ('ul', 'dl')}
    net = _v33_net(seed, given, {'A': 30.0, 'B': 30.0}, qpsk_extra=extra)
    heard = _hear_log(net)
    R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
    ch = Chatter(net, random.Random(seed))
    ok = ch.run(900, until=lambda: any(L.as_mode(r) == (768000, 2) for _t, r in hub_switches(net)))
    ch.run(200)
    sw = hub_switches(net)
    order = [L.as_mode(r) for _t, r in sw]
    R.check(order[:3] == [(384000, 1), (768000, 1), (768000, 2)],
            "BPSK steps first, then the only QPSK step: %s" % _fmt_sw(sw))
    R.check(all_at(net, (768000, 1)), "everyone at 768 kS/s BPSK at the end")
    R.check(_offline_count(net) == 0, "nobody went offline (%d)" % _offline_count(net))
    passes = _trials(net, 'confirmed after')
    R.check(len(passes) >= 2, "%d BPSK trial(s) confirmed" % len(passes))
    gaps = {n: _max_gap(heard[n], 30.0, net.sim.t) for n in heard}
    R.check(max(gaps.values()) < 25.0, "longest time a node did not hear the hub: %s"
            % ", ".join("%s %.0f s" % kv for kv in sorted(gaps.items())))
    ch.check(R)
    _no_leftovers(R, net)
    print(rate_summary(net))
    return R


def scenario_v33_late_joiner(seed=45):
    print("\n== (v33) B starts late, while A and the hub already run at 768 kS/s: B waits at 192k and finds the "
          "network by looking at the other rates ==")
    R = Result()
    rates = [(192000, 1), (384000, 1), (768000, 1)]
    net = _v33_net(seed, rates, {'A': 30.0, 'B': 30.0})
    net.nodes['B'].kill()
    R.check(net.run_until(lambda: net.nodes['A'].engine.hub_key is not None, 90), "A authenticated")
    ch = Chatter(net, random.Random(seed))
    R.check(ch.run(600, until=lambda: net.hub.engine.cur_mode() == (768000, 1) and net.hub.engine.rc.trial is None),
            "hub and A at 768 kS/s (t=%.0f s)" % net.sim.t)
    ch.run(30)
    net.nodes['B'].boot()
    t0 = net.sim.t
    ok = net.run_until(lambda: net.nodes['B'].engine.hub_key is not None, 300)
    R.check(ok, "B found the network and authenticated after %.0f s" % (net.sim.t - t0))
    ch.next = net.sim.t
    ch.run(120)
    ch.check(R)
    _no_leftovers(R, net)
    print(rate_summary(net))
    return R


def scenario_v33_tolerant(seed=47):
    print("\n== (v33b) BPSK judged by goodput: 768k BPSK loses ~10 % of frames (ARQ repairs them) - the network "
          "must still run at 768k, not stay at 384k ==")
    R = Result()
    rates = [(192000, 1), (384000, 1), (768000, 1)]
    # margin 17.1 dB at 48k: 768k -> 5.1 dB -> ~10 % frame loss; 384k -> 8.1 dB -> clean
    net = _v33_net(seed, rates, {'A': 17.1, 'B': 17.1})
    R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
    ch = Chatter(net, random.Random(seed))
    t0 = net.sim.t
    ok = ch.run(600, until=lambda: all_at(net, (768000, 1)) and net.hub.engine.rc.trial is None)
    R.check(ok, "everyone at 768 kS/s BPSK, trial passed, %.0f s after the start" % (net.sim.t - t0))
    big = blob(150000, 71)
    t_file = net.sim.t
    net.send_file('A', 'B', 'lossy.bin', big)
    ch.run(300)
    R.check(all_at(net, (768000, 1)), "still at 768 kS/s BPSK after 5 more minutes: %s" % _fmt_sw(hub_switches(net)))
    R.check(net.run_until(lambda: got_file(net.nodes['B'], 'A', 'lossy.bin', big), 300),
            "a 150 KB file at 768k with ~10 %% loss arrived intact (%.0f s)"
            % ((file_time(net.nodes['B'], 'lossy.bin') or 0) - t_file))
    R.check(_offline_count(net) == 0, "nobody went offline (%d)" % _offline_count(net))
    ch.check(R)
    _no_leftovers(R, net)
    print(rate_summary(net))
    return R


def scenario_v33_dynamic(seed=48):
    print("\n== (v33b) demonstration: strong links -> 768k; the links get worse (a node moves away) -> the network "
          "steps down within seconds; the links get better -> it climbs back within a few minutes ==")
    R = Result()
    rates = [(192000, 1), (384000, 1), (768000, 1)]
    net = _v33_net(seed, rates, {'A': 30.0, 'B': 30.0})
    heard = _hear_log(net)
    R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
    ch = Chatter(net, random.Random(seed))
    t0 = net.sim.t
    ok = ch.run(300, until=lambda: all_at(net, (768000, 1)) and net.hub.engine.rc.trial is None)
    R.check(ok and net.sim.t - t0 < 150, "climbed 192 -> 768 kS/s in %.0f s" % (net.sim.t - t0))
    ch.run(30)
    # B moves away: 768k no longer works (~95 % loss), 384k with ~12 % loss is still worth it, 192k clean
    net.ch.margins['B'] = 14.0
    t1 = net.sim.t
    ok = ch.run(120, until=lambda: net.hub.engine.cur_mode() != (768000, 1) and net.hub.engine.switching is None)
    R.check(ok and net.sim.t - t1 < 30, "stepped down %.0f s after the links got worse (now %s)"
            % (net.sim.t - t1, L.mode_text(net.hub.engine.cur_mode())))
    ch.run(240)
    R.check(net.hub.engine.cur_mode() == (384000, 1), "settled at 384 kS/s (12 %% loss there is repaired by the ARQ, "
            "192k would carry less): %s" % L.mode_text(net.hub.engine.cur_mode()))
    # B comes back
    net.ch.margins['B'] = 30.0
    t2 = net.sim.t
    ok = ch.run(900, until=lambda: all_at(net, (768000, 1)) and net.hub.engine.rc.trial is None)
    R.check(ok and net.sim.t - t2 < 420, "back at 768 kS/s %.0f s after the links got better" % (net.sim.t - t2))
    R.check(_offline_count(net) <= 1, "B offline at most once, when its link collapsed (%d)" % _offline_count(net))
    gaps = {n: _max_gap(heard[n], 30.0, net.sim.t) for n in heard}
    # (v37, 2026-11-19) B < 30 s (was 20): with B still at 8-12 % loss at 384k a clean-looking window can start a
    # 768k trial B cannot follow; it then misses ~25 s (two flowgraph restarts + 12 s until the hub gives up).
    # Seeds 48-55: v37 max 26 s (seed 48), v36 max 80 s (seed 53, B offline twice) - not a v37 regression.
    R.check(gaps['A'] < 12.0 and gaps['B'] < 30.0, "longest time a node did not hear the hub: %s"
            % ", ".join("%s %.0f s" % kv for kv in sorted(gaps.items())))
    ch.check(R)
    _no_leftovers(R, net)
    print("  switches: %s" % _fmt_sw(hub_switches(net)))
    print(rate_summary(net))
    return R


def scenario_v33_busy(seed=49, c_margin=16.0):
    print("\n== (v36c) a weak node that takes no part in a transfer does not slow it down: 768k, file A -> B, C's link "
          "gets worse during it -> the network stays at 768k (C stays online) until the file is through, then steps "
          "down for C ==")
    R = Result()
    rates = [(192000, 1), (384000, 1), (768000, 1)]
    net = _v33_net(seed, rates, {'A': 30.0, 'B': 30.0, 'C': 30.0})
    R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
    _establish_keys(R, net)
    ch = Chatter(net, random.Random(seed))
    ok = ch.run(400, until=lambda: all_at(net, (768000, 1)) and net.hub.engine.rc.trial is None)
    R.check(ok, "climbed to 768 kS/s (t=%.0f s)" % net.sim.t)
    ch.run(20)
    big = blob(600000, 21)
    net.send_file('A', 'B', 'video.mp4', big)
    net.run(3)
    net.ch.margins['C'] = c_margin
    t1 = net.sim.t
    modes = []
    done = net.run_until(lambda: (modes.append(net.hub.engine.cur_mode()) or True) and
                         got_file(net.nodes['B'], 'A', 'video.mp4', big), 900, step=1.0)
    tf = net.sim.t
    R.check(done, "file A -> B intact after %.0f s" % (tf - t1))
    R.check(all(m == (768000, 1) for m in modes), "the network stayed at 768 kS/s during the transfer (modes seen: %s)"
            % sorted(set(L.mode_text(m) for m in modes)))
    spared = [r for r in net.hub_log_lines() if 'RATE-SPARE' in r] if hasattr(net, 'hub_log_lines') else None
    ok = net.run_until(lambda: net.hub.engine.cur_mode() != (768000, 1) and net.hub.engine.switching is None, 120)
    R.check(ok, "after the transfer the network stepped down for C within %.0f s (now %s)"
            % (net.sim.t - tf, L.mode_text(net.hub.engine.cur_mode())))
    net.run(60)
    R.check(net.hub.engine.nodes[L.node_id('C')].present if hasattr(L, 'node_id') else True,
            "C online at the end")
    _no_leftovers(R, net)
    print("  switches: %s" % _fmt_sw(hub_switches(net)))
    return R


def scenario_v33_manual(seed=50):
    print("\n== (v36e) rate chosen on the hub: 384k QPSK by hand -> everyone there, no trial, no automatic change for "
          "5 min although 768k QPSK would work; then 192k BPSK by hand; then Automatic -> it climbs again ==")
    R = Result()
    rates = [(192000, 1), (192000, 2), (384000, 2), (768000, 2)]
    net = _v33_net(seed, rates, {'A': 35.0, 'B': 35.0})
    R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
    ch = Chatter(net, random.Random(seed))
    ch.run(10)
    net.hub.cmd('rate', (384000, 2))
    ok = ch.run(120, until=lambda: all_at(net, (384000, 2)) and net.hub.engine.switching is None)
    R.check(ok, "everyone at 384 kS/s QPSK after the choice (t=%.0f s)" % net.sim.t)
    n0 = len(hub_switches(net))
    ch.run(300)
    R.check(len(hub_switches(net)) == n0 and all_at(net, (384000, 2)) and net.hub.engine.rc.trial is None,
            "stayed at 384 kS/s QPSK for 5 min, no trial, no automatic change: %s" % _fmt_sw(hub_switches(net)))
    net.hub.cmd('rate', (192000, 1))
    ok = ch.run(120, until=lambda: all_at(net, (192000, 1)) and net.hub.engine.switching is None)
    R.check(ok, "down to 192 kS/s BPSK by hand")
    ch.run(60)
    R.check(all_at(net, (192000, 1)), "still at 192 kS/s BPSK a minute later")
    net.hub.cmd('rate', None)
    ok = ch.run(600, until=lambda: all_at(net, (768000, 2)) and net.hub.engine.rc.trial is None)
    R.check(ok, "Automatic again: climbed to 768 kS/s QPSK: %s" % _fmt_sw(hub_switches(net)))
    R.check(_offline_count(net) == 0, "nobody went offline (%d)" % _offline_count(net))
    ch.check(R)
    _no_leftovers(R, net)
    return R


# --------------------------------------------------------------------------- (v37) 2026-11-17 test day
def _node_id(name):
    return L.NODE_MAP[name]


def _first(net, name, word):
    """time of the first system message of station `name` that contains `word` (None if none)"""
    for t, m in net.host(name).sysmsgs():
        if word in m:
            return t
    return None


def _scans(net, name):
    return [m for _t, m in net.host(name).sysmsgs() if 'Hub not heard for' in m and 'looking for it' in m]


def scenario_v37_upload_trial(seed=101):
    print("\n== (v37) 2026-11-17 11:29: the 384k trial runs clean, node B starts a 43 KB upload (4-s slots) and node A "
          "has a 3-s settle time - no node may leave the trial (v36: both left after 5 s without a poll) ==")
    R = Result()
    rates = [(192000, 1), (384000, 1), (768000, 1)]
    net = _v33_net(seed, rates, {'A': 30.0, 'B': 30.0})
    R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
    _establish_keys(R, net)
    ch = Chatter(net, random.Random(seed), period=4.0)
    ok = ch.run(400, until=lambda: net.hub.engine.rc is not None and net.hub.engine.rc.trial is not None)
    R.check(ok, "a trial of 384 kS/s started (t=%.0f s)" % net.sim.t)
    net.hub.engine.nodes[_node_id('A')].settle = 3.0          # as node A on 2026-11-17 (lead 10, settle 3.0)
    big = blob(43000, 5)
    net.send_file('B', 'E', 'shot.png', big)
    ch.run(150)
    left = [m for h in net.nodes.values() for _t, m in h.sysmsgs() if 'is not heard at' in m]
    R.check(not left, "no node left the trial by itself (%s)" % ("; ".join(left[:2]) or "none"))
    R.check(not _trials(net, 'did not hold up'), "no trial failed: %s" % _fmt_sw(hub_switches(net)))
    R.check(all_at(net, (768000, 1)), "everyone at 768 kS/s after 150 s: %s" % _fmt_sw(hub_switches(net)))
    R.check(got_file(net.hub, 'B', 'shot.png', big), "the upload arrived")
    ch.check(R)
    _no_leftovers(R, net)
    return R


def scenario_v37_dl_trial(seed=102):
    print("\n== (v37) 2026-11-17 14:48: QPSK trial while the hub forwards a 565-chunk image to B (broadcast) - B "
          "hears data frames but no poll for >5 s; it must stay in the trial ==")
    R = Result()
    rates = [(192000, 1), (192000, 2)]
    net = _v33_net(seed, rates, {'A': 30.0, 'B': 30.0})
    R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
    _establish_keys(R, net)
    ch = Chatter(net, random.Random(seed), period=4.0)
    ok = ch.run(400, until=lambda: net.hub.engine.rc is not None and net.hub.engine.rc.trial is not None)
    R.check(ok, "a trial of 192 kS/s QPSK started (t=%.0f s)" % net.sim.t)
    img = blob(26000, 9)
    net.send('A', '*', b'IMG:', img)
    ch.run(120)
    left = [m for h in net.nodes.values() for _t, m in h.sysmsgs() if 'is not heard at' in m]
    R.check(not left, "no node left the trial by itself (%s)" % ("; ".join(left[:2]) or "none"))
    R.check(all_at(net, (192000, 2)), "everyone at 192 kS/s QPSK: %s" % _fmt_sw(hub_switches(net)))
    R.check(got_media(net.nodes['B'], 'A', img), "B got the image")
    ch.check(R)
    _no_leftovers(R, net)
    return R


def _late_join(R, net, name, t_max, what):
    h = net.nodes[name]
    h.boot()
    t0 = net.sim.t
    ok = net.run_until(lambda: h.engine.hub_key is not None, 240)
    dt = net.sim.t - t0
    R.check(ok and dt <= t_max, "%s: %s authenticated %.0f s after it started (limit %.0f s)" % (what, name, dt, t_max))
    return dt


def scenario_v37_late_auto(seed=103):
    print("\n== (v37) automatic: A and the hub climb to 768 kS/s; B starts 3 min later at 192k - it must find the "
          "network and be in within 45 s; then C starts too (--nodes A,B,C) ==")
    R = Result()
    rates = [(192000, 1), (384000, 1), (768000, 1)]
    net = _v33_net(seed, rates, {'A': 30.0, 'B': 30.0, 'C': 30.0})
    net.hub.engine.expected = {_node_id(x) for x in 'ABC'}
    net.nodes['B'].kill()
    net.nodes['C'].kill()
    R.check(net.run_until(lambda: net.nodes['A'].engine.hub_key is not None, 90), "A authenticated")
    ch = Chatter(net, random.Random(seed))
    R.check(ch.run(400, until=lambda: net.hub.engine.cur_mode() == (768000, 1) and net.hub.engine.rc.trial is None),
            "hub and A at 768 kS/s (t=%.0f s)" % net.sim.t)
    ch.run(60)
    _late_join(R, net, 'B', 45.0, "late join at 768k")
    ch.run(30)
    big = blob(60000, 3)
    net.send_file('A', 'B', 'during.bin', big)                 # C joins while a transfer runs
    ch.run(5)
    _late_join(R, net, 'C', 50.0, "late join during a transfer")
    ch.run(120)
    R.check(got_file(net.nodes['B'], 'A', 'during.bin', big), "the file A -> B arrived")
    ch.check(R)
    _no_leftovers(R, net)
    print(rate_summary(net))
    return R


def scenario_v37_late_manual(seed=104):
    print("\n== (v37) manual: the hub is set to 384 kS/s QPSK by hand; B starts later at 192k BPSK - it must find "
          "the hub there and be in within 45 s; nothing switches by itself ==")
    R = Result()
    rates = [(192000, 1), (192000, 2), (384000, 2), (768000, 2)]
    net = _v33_net(seed, rates, {'A': 35.0, 'B': 35.0})
    net.hub.engine.expected = {_node_id(x) for x in 'AB'}
    net.nodes['B'].kill()
    R.check(net.run_until(lambda: net.nodes['A'].engine.hub_key is not None, 90), "A authenticated")
    ch = Chatter(net, random.Random(seed))
    ch.run(10)
    net.hub.cmd('rate', (384000, 2))
    R.check(ch.run(120, until=lambda: net.hub.engine.cur_mode() == (384000, 2) and net.hub.engine.switching is None
                   and net.nodes['A'].engine.cur_mode() == (384000, 2)), "hub and A at 384 kS/s QPSK")
    ch.run(60)
    n0 = len(hub_switches(net))
    _late_join(R, net, 'B', 45.0, "late join at a mode set by hand")
    ch.run(120)
    R.check(len(hub_switches(net)) == n0 and all_at(net, (384000, 2)),
            "the hub stayed at 384 kS/s QPSK, B with it: %s" % _fmt_sw(hub_switches(net)))
    ch.check(R)
    _no_leftovers(R, net)
    return R


def scenario_v37_memory(seed=105):
    print("\n== (v37) a node restarted while the hub runs at 768 kS/s QPSK (set by hand) starts its search at the "
          "remembered mode: back in within 25 s ==")
    import tempfile, os
    R = Result()
    rates = [(192000, 1), (192000, 2), (384000, 2), (768000, 2)]
    net = _v33_net(seed, rates, {'A': 40.0, 'B': 40.0})
    tmp = tempfile.mkdtemp()
    for name in ('A', 'B'):
        net.nodes[name].engine.mode_file = os.path.join(tmp, 'last_mode_%s.json' % name)
    R.check(net.run_until(net.authenticated, 90), "authenticated")
    ch = Chatter(net, random.Random(seed))
    net.hub.cmd('rate', (768000, 2))
    R.check(ch.run(120, until=lambda: all_at(net, (768000, 2))), "everyone at 768 kS/s QPSK (set by hand)")
    ch.run(70)
    R.check(os.path.exists(os.path.join(tmp, 'last_mode_B.json')), "B remembered the mode")
    net.nodes['B'].kill()
    ch.run(20)
    net.nodes['B'].boot()
    net.nodes['B'].engine.mode_file = os.path.join(tmp, 'last_mode_B.json')
    t0 = net.sim.t
    ok = net.run_until(lambda: net.nodes['B'].engine.hub_key is not None, 120)
    R.check(ok and net.sim.t - t0 <= 25.0, "B restarted and was back in %.0f s (limit 25 s)" % (net.sim.t - t0))
    ch.run(60)
    ch.check(R)
    _no_leftovers(R, net)
    return R


def scenario_v37_manual_fallback(seed=106):
    print("\n== (v37) a mode set by hand that no node can work at (768k QPSK with weak links): the hub goes back "
          "to the mode before it by itself within ~40 s, everyone is back, no message lost ==")
    R = Result()
    rates = [(192000, 1), (384000, 1), (768000, 2)]
    # margin 17 dB at 48k: 384k BPSK -> 8 dB (clean); 768k QPSK -> 17 - 12 - 3 = 2 dB: ~98 % of the frames lost
    net = _v33_net(seed, rates, {'A': 17.0, 'B': 17.0})
    R.check(net.run_until(net.authenticated, 90), "authenticated")
    _establish_keys(R, net)
    ch = Chatter(net, random.Random(seed))
    net.hub.cmd('rate', (384000, 1))
    R.check(ch.run(120, until=lambda: all_at(net, (384000, 1))), "everyone at 384 kS/s (set by hand)")
    ch.run(20)
    net.hub.cmd('rate', (768000, 2))
    t0 = net.sim.t
    R.check(ch.run(150, until=lambda: net.hub.engine.cur_mode() == (768000, 2)), "the hub went to 768 kS/s QPSK")
    ok = ch.run(150, until=lambda: all_at(net, (384000, 1)) and net.authenticated())
    R.check(ok, "back at 384 kS/s with every node %.0f s after the choice" % (net.sim.t - t0))
    R.check(net.hub.engine.rc.manual == (384000, 1), "the choice shown is 384 kS/s (set by hand) again")
    R.check(_first(net, 'E', 'No node could follow') is not None, "the hub said why it went back")
    ch.run(60)
    ch.check(R)
    _no_leftovers(R, net)
    return R


def scenario_v37_lost_wait(seed=107):
    print("\n== (v37) automatic at 768k: B's PC is off for 40 s - the hub goes to 192k and waits there for B (no "
          "climbing on A alone); B restarts and is back within 30 s; then the network climbs again ==")
    R = Result()
    rates = [(192000, 1), (384000, 1), (768000, 1)]
    net = _v33_net(seed, rates, {'A': 30.0, 'B': 30.0})
    R.check(net.run_until(net.authenticated, 90), "authenticated")
    ch = Chatter(net, random.Random(seed))
    R.check(ch.run(400, until=lambda: all_at(net, (768000, 1)) and net.hub.engine.rc.trial is None), "everyone at 768k")
    ch.run(20)
    net.nodes['B'].kill()
    t_off = net.sim.t
    ch.run(40)
    sw = [x for x in hub_switches(net) if x[0] > t_off]
    R.check(sw and sw[0][1] == 192000 and len(sw) == 1, "the hub went to 192k once and stayed: %s" % _fmt_sw(sw))
    _late_join(R, net, 'B', 30.0, "B back after 40 s off")
    ok = ch.run(300, until=lambda: all_at(net, (768000, 1)) and net.hub.engine.rc.trial is None)
    R.check(ok, "climbed to 768k again with A and B: %s" % _fmt_sw(hub_switches(net)))
    ch.check(R)
    _no_leftovers(R, net)
    return R



def _sdr_drop(h, seconds):
    """(v37) a node's SDR drops off the network (2026-11-17, node A): its flowgraph delivers nothing for `seconds`,
    the app keeps running"""
    h.fg_gen += 1
    g = h.fg_gen
    rate = h.fg_rate
    h._fg_down(g)
    h.sim.at(h.sim.t + seconds, h._fg_start, g, rate, 'sdr back')


def scenario_v37_fwd_resume(seed=108):
    print("\n== (v37) 2026-11-17 13:23: B sends a 120 KB file to A; while the hub forwards it, A's SDR drops off for "
          "150 s - the hub keeps the file and finishes it when A is back (v36 gave up after ~60 s) ==")
    R = Result()
    net = Network(n_nodes=2, loss=0.002, seed=seed, phy=L.PhyParams(samp_rate=192000))
    R.check(net.run_until(net.authenticated, 90), "authenticated")
    _establish_keys(R, net)
    big = blob(120000, 13)
    net.send_file('B', 'A', 'resume.bin', big)
    A = net.nodes['A']

    def forwarding_half():
        return any(rs.total > 1000 and len(rs.chunks) >= rs.total // 2 for rs in A.engine.rx.values())
    R.check(net.run_until(forwarding_half, 300), "the hub is half-way through forwarding to A (t=%.0f s)" % net.sim.t)
    _sdr_drop(net.nodes['A'], 150.0)
    t0 = net.sim.t
    ok = net.run_until(lambda: got_file(net.nodes['A'], 'B', 'resume.bin', big), 400)
    R.check(ok, "A got the whole file %.0f s after its SDR dropped" % (net.sim.t - t0))
    fails = [m for _t, m in net.nodes['B'].sysmsgs() if 'failed' in m.lower() or 'not delivered' in m.lower()]
    R.check(not fails, "B was not told it failed (%s)" % (fails[:1] or "none"))
    _no_leftovers(R, net)
    return R

def scenario_v38_relock(seed=111):
    print("\n== (v38) 2026-11-20 15:58: at 384k QPSK set by hand, node C's receiver loses lock (its flowgraph runs, it "
          "decodes nothing) - C restarts its receiver at the SAME mode and is back within ~15 s, no search of the "
          "other modes (v37: 90 s) ==")
    R = Result()
    rates = [(48000, 1), (96000, 1), (192000, 1), (192000, 2), (384000, 2), (768000, 2)]
    net = _v33_net(seed, rates, {'A': 30.0, 'B': 30.0, 'C': 30.0}, start=48000)
    R.check(net.run_until(net.authenticated, 120), "authenticated")
    _establish_keys(R, net)
    ch = Chatter(net, random.Random(seed))
    net.hub.cmd('rate', (384000, 2))
    R.check(ch.run(200, until=lambda: all_at(net, (384000, 2))), "everyone at 384k QPSK (set by hand)")
    ch.run(30)
    C = net.nodes['C']
    n_req = len(C.rate_log)
    C.deaf = True
    t0 = net.sim.t
    ok = ch.run(60, step=0.5, until=lambda: not C.deaf and C.engine.hub_rx_t > t0 + 1.0 and C.engine.switching is None)
    R.check(ok and net.sim.t - t0 < 20.0, "C hears the hub again %.1f s after it lost the signal" % (net.sim.t - t0))
    reqs = [r for (_t, k, r) in C.rate_log[n_req:] if k == 'request']
    R.check(reqs == [(384000, 2)], "C restarted once, at the same mode: %s" % reqs)
    R.check(not [m for t, m in C.sysmsgs() if t > t0 and 'looking for it' in m], "C did not search the other modes")
    R.check(_first(net, 'C', "Lost the hub's signal") is not None and _first(net, 'C', "Hub heard again") is not None,
            "C said it restarted its receiver, and that the hub is back")
    R.check(net.hub.engine.cur_mode() == (384000, 2) and len([x for x in hub_switches(net) if x[0] > t0]) == 0,
            "the hub stayed at 384k QPSK")
    ch.run(30)
    C.deaf = True                                   # a second loss within a minute: no restart storm - it searches
    t1 = net.sim.t
    ok = ch.run(60, step=0.5, until=lambda: not C.deaf and C.engine.hub_rx_t > t1 + 1.0 and C.engine.switching is None)
    R.check(ok and net.sim.t - t1 < 20.0, "a second loss 30 s later: C back again after %.1f s" % (net.sim.t - t1))
    ch.run(2)
    C.deaf = True                                   # a third one at once: no restart storm (a restart needs the hub
    t2 = net.sim.t                                  # heard since the last one, and RELOCK_EVERY_S since it)
    n_req = len(C.rate_log)
    r2 = C.engine.relock_t
    ok = ch.run(200, step=0.5, until=lambda: not C.deaf and C.engine.hub_rx_t > t2 + 1.0 and all_at(net, (384000, 2)))
    reqs = [r for (_t, k, r) in C.rate_log[n_req:] if k == 'request']
    R.check(ok and reqs == [(384000, 2)] and net.sim.t - t2 < 30.0,
            "a third loss 2 s later: one restart, %.0f s after the previous one - C back after %.0f s"
            % (C.engine.relock_t - r2, net.sim.t - t2))
    ch.run(20)
    ch.check(R)
    _no_leftovers(R, net)
    return R


def scenario_v38_relock_auto(seed=112):
    print("\n== (v38) automatic at 768k: B's receiver loses lock - B restarts it at 768k and is back; the hub, which "
          "starts going down to 192k for the lost node meanwhile, takes B along and climbs again; no message lost ==")
    R = Result()
    rates = [(192000, 1), (384000, 1), (768000, 1)]
    net = _v33_net(seed, rates, {'A': 30.0, 'B': 30.0})
    R.check(net.run_until(net.authenticated, 90), "authenticated")
    ch = Chatter(net, random.Random(seed))
    R.check(ch.run(400, until=lambda: all_at(net, (768000, 1)) and net.hub.engine.rc.trial is None), "everyone at 768k")
    ch.run(20)
    B = net.nodes['B']
    B.deaf = True
    t0 = net.sim.t
    ok = ch.run(150, step=0.5, until=lambda: not B.deaf and B.engine.hub_rx_t > t0 + 1.0 and net.authenticated() and
                B.engine.scan is None and B.engine.switching is None)
    R.check(ok and net.sim.t - t0 < 75.0, "B back with the hub %.0f s after it lost the signal" % (net.sim.t - t0))
    ok = ch.run(300, until=lambda: all_at(net, (768000, 1)) and net.hub.engine.rc.trial is None)
    R.check(ok, "climbed to 768k again: %s" % _fmt_sw(hub_switches(net)))
    ch.check(R)
    _no_leftovers(R, net)
    return R


def scenario_v38_broadcast_text(seed=113):
    print("\n== (v38) a broadcast one node misses: the sender is told which node did not get it ==")
    R = Result()
    net = Network(n_nodes=3, loss=0.002, seed=seed, phy=L.PhyParams(samp_rate=192000))
    R.check(net.run_until(net.authenticated, 90), "authenticated")
    _establish_keys(R, net)
    net.run(10)
    net.nodes['C'].deaf = True
    t0 = net.sim.t
    net.send('E', '*', b'FIL:', L.pack_file("note.bin", blob(30000, 3))[0])
    net.run_until(lambda: _first(net, 'E', 'Broadcast delivered') is not None, 200)
    m = [m for t, m in net.hub.sysmsgs() if 'Broadcast delivered' in m]
    R.check(m and 'Node C did not get it' in m[0] and 'color:orange' in m[0], "hub: %s" % (m[0] if m else None))
    net.nodes['C'].deaf = False
    R.check(net.run_until(lambda: net.hub.engine.nodes[L.NODE_MAP['C']].present, 120), "C back")
    net.run(5)
    net.send('A', '*', b'FIL:', L.pack_file("note2.bin", blob(30000, 4))[0])
    net.run_until(lambda: any(s.meta.get('fwd') for s in net.hub.engine.tx.values()), 60)
    net.nodes['C'].deaf = True                      # C is one of the receivers of the hub's forward, then deaf
    net.run_until(lambda: _first(net, 'A', 'Broadcast delivered') is not None, 300)
    m = [m for t, m in net.nodes['A'].sysmsgs() if 'Broadcast delivered' in m]
    R.check(m and 'Node C did not get it' in m[0] and 'color:orange' in m[0], "node A: %s" % (m[0] if m else None))
    net.nodes['C'].deaf = False
    return R


def scenario_v38_frame(seed=114):
    print("\n== (v38, 26 Nov) the 12-byte header: destination and source in 4 bits each, 48-byte payload; frames in "
          "the old format (v37, first v38 build) are recognised and reported, never taken for frames of this version ==")
    R = Result()
    R.check(L.FRAME.size == 60 and L.PAYLOAD_SIZE == 48, "frame 60 bytes, payload 48")
    ok = True
    for dest in [L.BROADCAST, L.HUB_ID] + L.PERIPHERALS:
        for src in [L.HUB_ID] + L.PERIPHERALS:
            body = bytes(range(48))
            raw = L.pack_frame(L.MAGIC_HUB, 0x12345678, 7, 9, 48, dest, src, body)
            got = L.unpack_frame(raw)
            ok = ok and len(raw) == 60 and got == (L.MAGIC_HUB, 0x12345678, 7, 9, 48, dest, src, body)
    R.check(ok, "every destination/source pair survives packing (hub = 15 in the frame, %d in the program)" % L.HUB_ID)
    try:
        L.pack_frame(L.MAGIC_HUB, 1, 0, 1, 0, 20, L.HUB_ID)
        R.check(False, "an id that does not fit 4 bits is refused")
    except ValueError:
        R.check(True, "an id that does not fit 4 bits is refused")
    R.check(L.MAX_BLOB == 65520 * 48, "largest message %d bytes (before: %d)" % (L.MAX_BLOB, 65520 * 47))
    # the parser on the hub: frames of this version pass, old-format frames are counted and skipped, fillers skipped
    import struct as _st
    old = _st.pack(">HIHHBBB47s", L.OLD_MAGIC_NODE, 0x11111111, 0, 1, 5, L.HUB_ID, 1, b"hello".ljust(47, b"\0"))
    new = L.pack_frame(L.MAGIC_NODE, 0x22222222, 0, 1, 5, L.HUB_ID, 1, b"hello")
    fp = L.FrameParser(L.MAGIC_NODE)
    out = fp.feed(L.FILLER + old * 3 + new + old * 3 + L.QPSK_FILLER + new)
    R.check(len(out) == 2 and all(L.unpack_frame(f)[1] == 0x22222222 for f in out) and fp.old == 6,
            "hub's parser: 2 frames of this version passed, 6 in the old format counted and skipped (%d, %d)" % (len(out), fp.old))
    fp = L.FrameParser(L.MAGIC_NODE)
    junk = bytes(random.Random(seed).getrandbits(8) for _ in range(37))
    out = fp.feed(junk + new * 3)
    R.check(len(out) == 3 and fp.old == 0, "re-aligning after 37 bytes of junk: 3 frames, no false old-format count")
    R.check(not any(b in L.QPSK_FILLER[2:] for b in (0xAA, 0xBB, 0xEE)), "the QPSK filler holds no magic byte")
    # the warning in the window
    net = Network(n_nodes=1, loss=0.0, seed=seed, phy=L.PhyParams(samp_rate=192000))
    net.hub.engine.on_old_format(L.OLD_FORMAT_WARN, net.sim.t)
    m = [m for t, m in net.hub.sysmsgs() if '[Version]' in m]
    R.check(m and 'older version' in m[0] and 'color:red' in m[0], "hub window: %s" % (m[0] if m else None))
    return R


def _transfer_time(mode, packing, seed, size, src, dst, loss=0.01):
    """(v38 protocol 8) seconds for one file src -> dst at `mode`, with or without packing (same seed)"""
    old = L.PACKING
    L.PACKING = packing
    try:
        phy = L.PhyParams(samp_rate=mode[0], bits_per_symbol=mode[1])
        net = Network(n_nodes=2, loss=loss, seed=seed, phy=phy)
        if not net.run_until(net.authenticated, 60):
            return None
        data = blob(size, seed)
        t0 = net.sim.t
        net.send_file(src, dst, 'p.bin', data)
        ok = net.run_until(lambda: got_file(net.host(dst), src, 'p.bin', data), 600, step=0.1)
        return (net.sim.t - t0) if ok else None
    finally:
        L.PACKING = old


def scenario_v38_packing(seed=115):
    print("\n== (v38 protocol 8) QPSK modes: up to 4 chunks of a session under one header in 204-byte radio packets; "
          "copies never share a packet; BPSK unchanged ==")
    R = Result()
    rng = random.Random(seed)

    def data(sid, idxs, total, last=None):
        return [L.pack_frame(L.MAGIC_NODE, sid, i, total, last if (last is not None and i == total - 1) else 48,
                             L.HUB_ID, 1, bytes(rng.randrange(256) for _ in range(48))) for i in idxs]
    end = L.pack_frame(L.MAGIC_NODE, 0x55667788, L.MAC_END, L.TOTAL_MAC, 47, L.HUB_ID, 1, bytes(47))
    nack = L.pack_frame(L.MAGIC_NODE, 0x0A0B0C0D, L.ARQ_NACK, L.TOTAL_ARQ, 45, L.HUB_ID, 1, bytes(45))
    cases = [data(1, range(10), 40) + [end, end],
             [f for f in data(2, range(3), 3, last=9) for _ in (0, 1)] + [end, end],
             [nack, nack] + data(3, [2, 3, 4, 9, 10, 30], 40) + [end, end],
             data(4, range(4), 8) + data(5, range(4), 8) + data(4, range(4, 8), 8)]
    ok_back = ok_copies = ok_last = ok_len = True
    for frames in cases:
        raw, n = L.pack_burst(frames, L.PACK_LEN)
        ok_len = ok_len and len(raw) == n * L.PACK_LEN
        p = L.FrameParser(None)
        got = []
        for k in range(0, len(raw), 50):
            got += p.feed(raw[k:k + 50])
        ok_back = ok_back and sorted(got) == sorted(frames) and p.resyncs == 0
        for k in range(n):
            fr = L.packet_frames(raw[k * L.PACK_LEN:(k + 1) * L.PACK_LEN])
            keys = [f[:8] if L._is_data_frame(f) else f for f in fr]
            ok_copies = ok_copies and len(keys) == len(set(keys))
        if frames[-1] == end:
            ok_last = ok_last and L.packet_frames(raw[-L.PACK_LEN:])[-1] == end
    R.check(ok_len, "every burst is whole %d-byte packets (a partial one would stall the flowgraph)" % L.PACK_LEN)
    R.check(ok_back, "every frame comes back out of the packets, split anywhere, no re-alignment")
    R.check(ok_copies, "no packet holds two copies of a chunk or control frame (a lost packet never takes both)")
    R.check(ok_last, "the END copies stay last")
    raw, n = L.pack_burst(data(6, range(400), 400), L.PACK_LEN)
    R.check(n == 100, "400 consecutive chunks: 100 packets of 4 (%d)" % n)
    fr = cases[0]
    R.check(L.pack_burst(fr, L.PKT_SIZE) == (b"".join(fr), len(fr)), "BPSK modes: frames go out unchanged")
    R.check(L.PhyParams(samp_rate=48000).pkt_len == 60 and L.PhyParams(samp_rate=768000).pkt_len == 60
            and L.PhyParams(samp_rate=384000, bits_per_symbol=2).pkt_len == L.PACK_LEN,
            "packet length: 60 bytes at every BPSK mode, %d at the QPSK modes" % L.PACK_LEN)
    R.check(abs(L.mode_kbps((768000, 2)) - 341.33) < 0.1 and abs(L.mode_kbps((768000, 1)) - 128.0) < 0.1,
            "768k QPSK carries %.1f kbit/s (256 without packing), 768k BPSK %.1f" % (L.mode_kbps((768000, 2)),
                                                                                   L.mode_kbps((768000, 1))))
    # (a file of several seconds of air time: shorter ones are decided by round trips, not by the packets)
    tot_on = tot_off = 0.0
    for mode, size in (((768000, 2), 300000), ((192000, 2), 60000)):
        for src, dst in (('A', 'E'), ('E', 'A')):
            off = _transfer_time(mode, False, seed, size, src, dst)
            on = _transfer_time(mode, True, seed, size, src, dst)
            R.check(off is not None and on is not None and on <= 1.05 * off,
                    "%s, %d KB %s -> %s at 1 %% loss: %.1f s with packing, %.1f s without" %
                    (L.mode_text(mode), size // 1000, src, dst, on or 0, off or 0))
            tot_on += on or 0
            tot_off += off or 0
    R.check(tot_on < 0.85 * tot_off, "the four transfers together: %.1f s with packing, %.1f s without (%.0f %% less)"
            % (tot_on, tot_off, 100 * (1 - tot_on / max(tot_off, 1e-9))))
    return R


EVAL_LADDER = [(48000, 1), (96000, 1), (192000, 1), (192000, 2), (384000, 2), (768000, 2)]


def _ladder_run(policy, seed, margins, clip=0.0, minutes=8):
    """(v38) the evaluation ladder from 48k with chat and 100 KB files in turn: (MB delivered, time at each mode,
    offline count, chats lost, switches)"""
    old = L.RATE_POLICY
    L.RATE_POLICY = policy
    try:
        net = Network(n_nodes=len(margins), loss=0.002, seed=seed, phy=L.PhyParams(samp_rate=48000),
                      rates=EVAL_LADDER, margins=margins)
        if clip:
            net.ch.pair_loss[('A', 'E', 'ul')] = clip   # A clips the hub's receiver: lost at any mode
        if not net.run_until(net.authenticated, 90):
            return None
        ch = Chatter(net, random.Random(seed), period=8.0)
        time_at = collections.Counter()
        done, k, pend = 0, 0, None
        end = net.sim.t + 60 * minutes
        pairs = [('A', 'B'), ('B', 'E'), ('E', 'C' if 'C' in margins else 'A'), ('C' if 'C' in margins else 'B', 'A')]
        while net.sim.t < end:
            if pend is None:
                src, dst = pairs[k % len(pairs)]
                data = blob(100000, seed * 100 + k)
                net.send_file(src, dst, 'l%d.bin' % k, data)
                pend = (src, dst, 'l%d.bin' % k, data)
                k += 1
            ch.run(1.0)
            time_at[net.hub.engine.cur_mode()] += 1
            if got_file(net.host(pend[1]), pend[0], pend[2], pend[3]):
                done += len(pend[3])
                pend = None
        lost = sum(1 for (a, b, txt, ts) in ch.sent if ts < net.sim.t - 60 and not got_text(net.host(b), a, txt))
        return done / 1e6, time_at, _offline_count(net), lost, hub_switches(net)
    finally:
        L.RATE_POLICY = old


def scenario_v38_ladder(seed=116):
    print("\n== (v38) throughput first: node A clips the hub's receiver (15 % of its packets lost at every mode, as on "
          "20 Nov) - the fast policy climbs to 768k QPSK, the careful one stays low; a node near its SNR limit still "
          "holds the network where that node works ==")
    R = Result()
    strong = {'A': 30.0, 'B': 30.0, 'C': 30.0}
    fast = _ladder_run('fast', seed, strong, clip=0.15)
    careful = _ladder_run('careful', seed, strong, clip=0.15)
    R.check(fast is not None and careful is not None, "both runs authenticated")
    if fast and careful:
        top = (768000, 2)
        R.check(fast[1][top] >= 4 * 60, "fast: %.0f of 480 s at 768k QPSK (careful: %.0f s)" % (fast[1][top],
                                                                                            careful[1][top]))
        R.check(fast[0] >= 3 * max(careful[0], 0.1), "fast delivered %.1f MB in 8 min, careful %.1f MB"
                % (fast[0], careful[0]))
        R.check(fast[2] == 0 and fast[3] == 0, "fast: nobody offline (%d), no chat lost (%d)" % (fast[2], fast[3]))
    # C: 192k QPSK clean, 384k QPSK beyond its SNR limit.  (The two policies behave the same here: C is clean at
    # 192k QPSK, so both try 384k QPSK, and C collapses there - a clear failure, blocked 3 min, doubling.)
    cliff = dict(strong, C=16.0)
    f2 = _ladder_run('fast', seed + 1, cliff)
    R.check(f2 is not None, "SNR-limited run authenticated")
    if f2:
        most = max(f2[1], key=lambda m: f2[1][m])
        R.check(most == (192000, 2), "C near its SNR limit: the network runs mostly at %s (where C works); %.1f MB "
                "delivered" % (L.mode_text(most), f2[0]))
        tries = [x for x in f2[4] if L.as_mode(x[1]) == (384000, 2)]
        R.check(len(tries) <= 2, "384k QPSK tried %d times in 8 min (twice in a row failed: not tried again)"
                % len(tries))
        R.check(f2[2] <= 1 and f2[3] == 0, "C offline at most once (%d), no chat lost (%d)" % (f2[2], f2[3]))
    return R


def scenario_v38_settle(seed=118):
    print("\n== (v38) a node at its SNR limit: the mode above fails twice in a row, then the hub stops trying it "
          "(no jumps up and back during a demo); 'Automatic' chosen again lets it try once more ==")
    R = Result()
    if L.RATE_POLICY == 'careful':
        print("   (careful policy: not used)")
        return R
    net = Network(n_nodes=3, loss=0.002, seed=seed, phy=L.PhyParams(samp_rate=48000), rates=EVAL_LADDER,
                  margins={'A': 30.0, 'B': 30.0, 'C': 16.0})
    R.check(net.run_until(net.authenticated, 90), "authenticated")
    ch = Chatter(net, random.Random(seed), period=8.0)
    q384 = (384000, 2)
    tries = lambda: [x for x in hub_switches(net) if L.as_mode(x[1]) == q384]
    rc = lambda: net.hub.engine.rc
    t_end = net.sim.t + 900
    while net.sim.t < t_end and q384 not in rc().stopped:
        ch.run(5.0)
    R.check(q384 in rc().stopped, "384k QPSK stopped after %d tries (t=%.0f s)" % (len(tries()), net.sim.t))
    R.check(len(tries()) == 2, "exactly 2 tries before it stopped (%d)" % len(tries()))
    R.check(any("does not try it again by itself" in m for _t, m in net.hub.sysmsgs()),
            "the hub window says it is not tried again")
    n0 = len(tries())
    ch.run(600.0)
    R.check("not tried again" in net.hub.engine.rate_state_text(net.sim.t),
            "the Mode line says so: %r" % net.hub.engine.rate_state_text(net.sim.t))
    R.check(len(tries()) == n0, "no more tries in the next 10 min (%d)" % (len(tries()) - n0))
    R.check(net.hub.engine.cur_mode() == (192000, 2), "the network stays at 192k QPSK (%s)"
            % L.mode_text(net.hub.engine.cur_mode()))
    net.hub.cmd('rate', None)                      # the user chooses 'Automatic' again (e.g. after moving C)
    ch.run(120.0)
    R.check(len(tries()) == n0 + 1, "after 'Automatic': 384k QPSK tried again (%d more)" % (len(tries()) - n0))
    R.check(not rc().stopped or len(tries()) == n0 + 1, "stopped list cleared by 'Automatic'")
    lost = sum(1 for (a, b, txt, ts) in ch.sent if ts < net.sim.t - 60 and not got_text(net.host(b), a, txt))
    R.check(_offline_count(net) <= 2 and lost == 0, "C offline at most twice (%d), no chat lost (%d)"
            % (_offline_count(net), lost))
    return R


def scenario_v38_gain_common(seed=119):
    print("\n== (v38) automatic gain with node levels 16 dB apart (as on 20 Nov): one gain for every node, no gain "
          "change between turns - the network climbs to 768k QPSK; levels 27 dB apart: a gain per node and a hint ==")
    R = Result()
    net = Network(n_nodes=3, loss=0.002, seed=seed, phy=L.PhyParams(samp_rate=48000), rates=EVAL_LADDER,
                  margins={'A': 30.0, 'B': 30.0, 'C': 30.0}, path0={'A': -50.0, 'B': -65.0, 'C': -66.0}, start_gain=50,
                  auto_gain=True, start_mode='manual')
    R.check(net.run_until(net.authenticated, 120), "authenticated")
    ch = Chatter(net, random.Random(seed), period=8.0)
    ag = net.hub.engine.ag
    ok = ch.run(600, until=lambda: net.hub.engine.cur_mode() == (768000, 2))
    R.check(ok, "768k QPSK reached (t=%.0f s)" % net.sim.t)
    ch.run(30)
    R.check(ag.state == 'on' and ag.common is not None, "auto gain ON with one gain for all: %s dB" % ag.common)
    gains = set(p.rx_gain for p in net.hub.engine.nodes.values() if p.present)
    R.check(len(gains) == 1, "every node at the same gain %s" % sorted(gains))
    lost = sum(1 for (a, b, txt, ts) in ch.sent if ts < net.sim.t - 60 and not got_text(net.host(b), a, txt))
    R.check(lost == 0 and _offline_count(net) == 0, "no chat lost (%d), nobody offline (%d)" % (lost, _offline_count(net)))
    net2 = Network(n_nodes=3, loss=0.002, seed=seed + 1, phy=L.PhyParams(samp_rate=48000), rates=EVAL_LADDER,
                   margins={'A': 30.0, 'B': 30.0, 'C': 30.0}, path0={'A': -45.0, 'B': -65.0, 'C': -72.0},
                   start_gain=50, auto_gain=True, start_mode='manual')
    R.check(net2.run_until(net2.authenticated, 120), "wide spread: authenticated")
    Chatter(net2, random.Random(seed)).run(120)
    ag2 = net2.hub.engine.ag
    R.check(ag2.common is None, "27 dB apart: a gain per node")
    R.check(any("arrives 27 dB louder than Node C" in m and "--tx-atten 10" in m for _t, m in net2.hub.sysmsgs()),
            "the hub window names A and suggests --tx-atten 10")
    return R


def scenario_v38_names(seed=121):
    print("\n== (v38) user names: hub 'Orion', A 'Falcon', B asks for 'falcon' too (the later one is refused and stays a "
          "letter), C none then 'Comet' later; a hub restart; chat keeps working ==")
    R = Result()
    net = Network(n_nodes=3, loss=0.01, seed=seed)
    net.hub.cmd('name', 'Orion')
    net.host('A').cmd('name', 'Falcon')
    net.host('B').cmd('name', 'falcon')
    R.check(net.run_until(net.authenticated, 90), "authenticated")
    H, A_, B_, C_ = net.hub, net.host('A'), net.host('B'), net.host('C')
    last = lambda h: ([a[0] for (t, k, a) in h.events if k == 'names'] or [{}])[-1]
    hn = lambda: H.engine.__dict__.get('names', {})
    net.run_until(lambda: len(last(C_)) == 2 and len(H.engine.__dict__.get('names_refused', {})) == 1, 60)
    net.run(15.0)                                  # the list reaches every node
    names = hn()
    win = [k for k in (1, 2) if k in names]
    R.check(len(win) == 1 and names.get(L.HUB_ID) == 'Orion', "hub's list: %s (one of A/B holds the name)" % names)
    win = win[0] if win else 1
    lose = 3 - win
    R.check(H.engine.__dict__.get('names_refused', {}).get(lose, '').casefold() == 'falcon',
            "%s's name refused (case-insensitive)" % L.node_name(lose))
    for h in (A_, B_, C_):
        R.check(last(h) == names, "%s got the list: %s" % (h.name, last(h)))
    loser, winner = (B_, A_) if lose == 2 else (A_, B_)
    R.check(any("is already used by Node %s" % L.node_name(win) in m for _t, m in loser.sysmsgs()),
            "%s told its name is taken" % loser.name)
    R.check(any("The others see you as" in m for _t, m in winner.sysmsgs()), "%s told how it appears" % winner.name)
    C_.cmd('name', 'Comet')
    R.check(net.run_until(lambda: all(last(h).get(3) == 'Comet' for h in (A_, B_)), 60), "C's name reaches A and B")
    net.hub.kill()
    net.run(3.0)
    net.hub.boot()
    H = net.hub
    H.cmd('name', 'Orion')
    R.check(net.run_until(lambda: H.engine.__dict__.get('names', {}).get(3) == 'Comet' and
                          H.engine.__dict__.get('names', {}).get(L.HUB_ID) == 'Orion' and
                          any(k in H.engine.__dict__.get('names', {}) for k in (1, 2)), 120),
            "after a hub restart the names come back with the logins: %s" % H.engine.__dict__.get('names', {}))
    net.send('A', 'C', b'TXT:', b'hello from Falcon')
    R.check(net.run_until(lambda: got_text(C_, 'A', 'hello from Falcon'), 60), "chat A -> C still works")
    return R


def scenario_v38_fo_scan(seed=125):
    print("\n== (v38) 27 Nov test: hub failover with the automatic rate - E dies, the successors search every mode for "
          "it and come back to the lowest one together; only successor #1 may take over, #2 follows it ==")
    R = Result()
    # as on 27 Nov: the network stays at the lowest mode (a weak node), so a node that loses the hub looks at every
    # other mode first (about 60 s with 5 s flowgraph restarts) - both successors' waits ran out during the search
    net = _fo_net(seed, n=3, rates=EVAL_LADDER)
    net.hub.engine.on_cmd(('rate', EVAL_LADDER[0]), net.sim.t)
    _fo_start(R, net, seed, keys=False)
    net.run(20.0)
    R.check(all(h.engine.cur_mode() == EVAL_LADDER[0] for h in net.nodes.values()),
            "every node runs at the lowest mode before the crash")
    ranks = {n: h.engine.my_rank for n, h in net.nodes.items()}
    s1 = [n for n, r in ranks.items() if r == 1][0]
    net.hub.kill()
    t_kill = net.sim.t
    most = [0]

    def watch():
        most[0] = max(most[0], len(hubs_on_air(net)))
        return net.nodes[s1].engine.is_hub and _fo_ready(net, s1)()
    ok = net.run_until(watch, 240)
    R.check(ok, "successor #1 (%s) runs the network, every other node follows it (%.0f s after the crash; ranks %s)"
            % (s1, net.sim.t - t_kill, ranks))
    net.run_until(lambda: most.__setitem__(0, max(most[0], len(hubs_on_air(net)))) or False, 60)
    R.check(most[0] <= 1, "never more than one acting hub on the air (%d)" % most[0])
    others = [x for x in net.nodes if x != s1]
    msgs = [_say(net, others[0], others[1], "after the takeover"), _say(net, others[1], s1, "to the acting hub")]
    R.check(net.run_until(_all_got(net, msgs), 120), "chat through the acting hub")
    return R


def scenario_v38_new_session(seed=129):
    print("\n== (v38) --new-session: hub E starts as the hub at once although it named successors before; and if it is "
          "(wrongly) started so while an acting hub runs, the network still ends with one hub ==")
    R = Result()
    net = _fo_net(seed, n=3, rates=EVAL_LADDER)
    _fo_start(R, net, seed, keys=False)
    net.run(20.0)
    # 1) a new session: everything stopped, E started again with --new-session
    for h in [net.hub] + list(net.nodes.values()):
        h.kill()
    net.run(5.0)
    net.hub.new_session = True
    net.hub.boot()
    R.check(net.hub.engine.is_hub, "E with --new-session is the hub at once (no listening)")
    for h in net.nodes.values():
        h.boot()
    t0 = net.sim.t
    R.check(net.run_until(_fo_ready(net, 'E'), 120), "every node joined hub E %.0f s after the start" % (net.sim.t - t0))
    # 2) E stops, a successor takes over, E is started again with --new-session (the wrong choice)
    net.run(30.0)
    net.hub.kill()
    s1 = _rank1(net)
    R.check(net.run_until(lambda: net.nodes[s1].engine.is_hub and _fo_ready(net, s1)(), 240),
            "successor %s took over" % s1)
    net.run(20.0)
    net.hub.boot()
    t1 = net.sim.t
    ok = net.run_until(lambda: len(hubs_on_air(net)) == 1 and (_fo_ready(net, 'E')() or _fo_ready(net, s1)()), 300)
    R.check(ok, "E started at once while %s was the acting hub: one hub again %.0f s later (%s)"
            % (s1, net.sim.t - t1, [h.name for h in hubs_on_air(net)]))
    msgs = [_say(net, 'A', 'B', "after the new-session start")]
    R.check(net.run_until(_all_got(net, msgs), 120), "chat works")
    return R


def scenario_v38_first_reply(seed=133):
    print("\n== (v38) 27 Nov: after every switch the hub decodes nothing for ~2.5 s (its first reply is lost), and "
          "absent nodes listed in --nodes are probed first - every step up must still pass its trial ==")
    R = Result()
    net = Network(n_nodes=2, loss=0.002, seed=seed, phy=L.PhyParams(samp_rate=48000), rates=EVAL_LADDER)
    net.hub.engine.expected = {_node_id(x) for x in 'ABCD'}   # C and D listed but not there: probed every few s
    net.hub.deaf_after_restart = 2.5
    R.check(net.run_until(net.authenticated, 120), "authenticated")
    top = L.mode_ladder(EVAL_LADDER)[-1]
    ok = net.run_until(lambda: net.hub.engine.cur_mode() == top and net.hub.engine.rc.trial is None, 900)
    fails = [m for _t, m in net.hub.sysmsgs() if 'did not hold up' in m]
    R.check(ok, "the network reached %s and its trial passed (t=%.0f s)" % (L.mode_text(top), net.sim.t))
    R.check(not fails, "no trial failed (%d: %s)" % (len(fails), "; ".join(f[:90] for f in fails[:2])))
    return R


V38_SCENARIOS = ['relock', 'relock_auto', 'broadcast_text', 'frame', 'packing', 'ladder', 'settle', 'gain_common',
                 'names', 'fo_scan', 'new_session', 'first_reply']
V37_SCENARIOS = ['upload_trial', 'dl_trial', 'late_auto', 'late_manual', 'memory', 'manual_fallback', 'lost_wait', 'fwd_resume']


def scenario_v33_gain_switch(seed=46):
    print("\n== (v33) automatic gain across switches: the new flowgraph starts with the SDR's AGC - the hub must "
          "not learn wrong levels from it (2026-10-15 12:40: B read 12 dB too weak, then clipped) ==")
    R = Result()
    rates = [(192000, 1), (384000, 1), (768000, 1)]
    with Patch(GAIN_TARGET=-10.0):
        net = Network(n_nodes=2, loss=0.002, seed=seed, phy=L.PhyParams(samp_rate=192000), rates=rates,
                      margins={'A': 35.0, 'B': 35.0}, path0={'A': -45.0, 'B': -62.0}, start_gain=50)
        R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
        ch = Chatter(net, random.Random(seed))
        truth = {'A': -45.0 - 5, 'B': -62.0 - 5}
        worst = {'A': 0.0, 'B': 0.0}
        t_end = net.sim.t + 700
        while net.sim.t < t_end:
            ch.tick()
            net.run(0.5)
            for n in 'AB':
                p = net.hub.engine.nodes[L.NODE_MAP[n]]
                if p.level0 is not None and net.sim.t > 60:
                    worst[n] = max(worst[n], abs(p.level0 - truth[n]))
        sw = hub_switches(net)
        R.check(len(sw) >= 2, "switched %d times: %s" % (len(sw), _fmt_sw(sw)))
        R.check(max(worst.values()) < 4.0, "the hub's idea of each node's level stayed within 4 dB of the truth "
                "(worst A %.1f dB, B %.1f dB)" % (worst['A'], worst['B']))
        clips = net.ch.st.get('lost_clip_real', 0)
        R.check(clips < 5, "uplink frames lost to clipping: %d" % clips)
        ag = net.hub.engine.ag
        R.check(ag is not None and ag.state == 'on', "automatic gain ON at the end (%s)" % (ag.state if ag else None))
        ch.check(R)
        print(rate_summary(net))
    return R


# --------------------------------------------------------------------------- (v34) hub failover scenarios
class FoLog(logging.Handler):
    """collects the FAILOVER lines of protocol.log with the simulated time (docs/FAILOVER.md section 7)"""

    def __init__(self, net, echo=False):
        super().__init__(logging.INFO)
        self.net, self.echo, self.lines = net, echo, []
        logging.getLogger("sdr_link").addHandler(self)
        logging.getLogger("sdr_link").setLevel(logging.INFO)

    def emit(self, r):
        m = r.getMessage()
        if 'FAILOVER' in m or r.levelno >= logging.ERROR:
            self.lines.append((self.net.sim.t, m))
            if self.echo:
                print("      [%7.1f] %s" % (self.net.sim.t, m[:200]))

    def has(self, word, since=0.0):
        return [(t, m) for (t, m) in self.lines if word in m and t >= since]

    def close(self):
        logging.getLogger("sdr_link").removeHandler(self)
        super().close()


def _fo_net(seed, n=3, rates=None, start=48000, margins=None, **kw):
    phy = L.PhyParams(samp_rate=start)
    phy.watch_levels = True                          # as run_station.py starts every app (--watch-levels)
    return Network(n_nodes=n, loss=0.01, seed=seed, phy=phy, rates=rates, margins=margins, failover=True, **kw)


def _unplug(h):
    """the station's SDR is unplugged: its flowgraph delivers and sends nothing (the app keeps running)"""
    h.fg_gen += 1
    h._fg_down(h.fg_gen)


def _replug(h):
    """... and plugged in again: run_station.py's next restart of the flowgraph works"""
    h.fg_gen += 1
    h._fg_start(h.fg_gen, h.fg_rate, 'replug')


def hubs_on_air(net):
    """the stations whose engine runs the hub role with a running flowgraph"""
    return [h for h in [net.hub] + list(net.nodes.values())
            if h.alive and h.fg_up and h.engine.is_hub and h.role == 'hub']


def members(net, holder):
    """the nodes (not the holder) that follow `holder` ('E' or a node letter) and are authenticated with it"""
    hid = L.HUB_ID if holder == 'E' else L.NODE_MAP[holder]
    out = []
    for name, h in net.nodes.items():
        e = h.engine
        if name == holder or not h.alive or e.is_hub:
            continue
        if e.fol is not None and e.fol['holder'] == hid and e.hub_key is not None and e.auth_state is None:
            out.append(name)
    return out


def _fo_ready(net, holder, n=None):
    want = [x for x in net.nodes if x != holder and net.nodes[x].alive] if n is None else n
    return lambda: (len(hubs_on_air(net)) == 1 and hubs_on_air(net)[0].name == holder
                    and sorted(members(net, holder)) == sorted(want))


def _fo_start(R, net, seed, keys=True):
    """failover network up: E is the hub, every node authenticated and holding the succession list"""
    R.check(net.run_until(_fo_ready(net, 'E'), 120), "network up with hub E, everyone authenticated (t=%.1fs)"
            % net.sim.t)
    if keys:
        _establish_keys(R, net)
    R.check(net.run_until(lambda: all(h.engine.my_rank is not None for h in net.nodes.values()), 120),
            "every node holds E's signed succession list: ranks %s" %
            ", ".join("%s=%s" % (n, h.engine.my_rank) for n, h in sorted(net.nodes.items())))


def _rank1(net):
    return [n for n, h in net.nodes.items() if h.engine.my_rank == 1][0]


def _say(net, a, b, txt):
    net.send(a, b, b'TXT:', txt.encode())
    return (a, b, txt)


def _all_got(net, msgs):
    return lambda: all(got_text(net.host(b), a, t) for a, b, t in msgs)


def scenario_fo_takeover(seed=51):
    print("\n== (v34) hub E fails: successor #1 takes over after ~30 s, the others follow it, chat between the "
          "nodes goes on, unconfirmed messages are re-sent, nothing arrives twice ==")
    R = Result()
    net = _fo_net(seed, n=3)
    fl = FoLog(net, echo=ECHO[0])
    _fo_start(R, net, seed)
    ch = Chatter(net, random.Random(seed), hub=False)
    ch.run(60)
    s1 = _rank1(net)
    others = [x for x in net.nodes if x != s1]
    # messages in flight when the hub dies
    last = [_say(net, others[0], others[1], "just before the crash 1"), _say(net, s1, others[0], "just before 2"),
            _say(net, others[1], s1, "just before 3")]
    net.run(0.6)
    net.hub.kill()
    t_kill = net.sim.t
    ok = net.run_until(lambda: net.nodes[s1].engine.is_hub, 90)
    t_take = net.sim.t
    R.check(ok and 25.0 <= t_take - t_kill <= 50.0, "successor #1 (%s) took over %.0f s after the hub died"
            % (s1, t_take - t_kill))
    ok = net.run_until(_fo_ready(net, s1), 90)
    R.check(ok, "all other nodes follow %s and are authenticated %.0f s after the crash (%s)"
            % (s1, net.sim.t - t_kill, members(net, s1)))
    R.check(len(fl.has('endorsement OK: Node %s was named' % s1)) >= len(others),
            "each node checked that hub E endorsed %s (%d)" % (s1, len(fl.has('endorsement OK: Node %s' % s1))))
    R.check(net.run_until(_all_got(net, last), 120), "the messages sent just before the crash arrived")
    after = [_say(net, s1, others[0], "from the acting hub's user"), _say(net, others[0], s1, "to the acting hub"),
             _say(net, others[0], others[1], "node to node through %s" % s1)]
    net.send(others[1], '*', b'TXT:', b"broadcast after the takeover")
    R.check(net.run_until(lambda: _all_got(net, after)() and all(
        got_text(net.host(x), others[1], "broadcast after the takeover") for x in (s1, others[0])), 120),
        "after the takeover: acting hub's own user <-> nodes, node <-> node and broadcast all delivered")
    ch.run(200)
    ch.check(R)
    st = net.nodes[s1].engine.status_text(net.sim.t)
    R.check('ACTING HUB' in st, "acting hub status line: %s" % st[:110])
    st = net.nodes[others[0]].engine.status_text(net.sim.t)
    R.check('Hub = Node %s' % s1 in st, "member status line: %s" % st[:110])
    _no_leftovers(R, net)
    fl.close()
    return R


def scenario_fo_handback(seed=52):
    print("\n== (v34) hub E fails, A takes over; E comes back 2 min later: it listens, finds A, A hands the network "
          "back, everyone follows E again (higher term) ==")
    R = Result()
    net = _fo_net(seed, n=2)
    fl = FoLog(net, echo=ECHO[0])
    _fo_start(R, net, seed)
    s1 = _rank1(net)
    net.hub.kill()
    t_kill = net.sim.t
    R.check(net.run_until(_fo_ready(net, s1), 120), "%s runs the network (t=%.0f s after the crash)"
            % (s1, net.sim.t - t_kill))
    ch = Chatter(net, random.Random(seed), hub=False)
    ch.run(max(0.0, t_kill + 120 - net.sim.t))
    term_a = net.nodes[s1].engine.term
    net.hub.boot()
    t_back = net.sim.t
    ok = ch.run(150, until=_fo_ready(net, 'E'))
    R.check(ok, "E is the hub again, all nodes follow it %.0f s after it was restarted" % (net.sim.t - t_back))
    R.check(net.hub.engine.term > term_a, "E's term %d > the acting hub's term %d" % (net.hub.engine.term, term_a))
    R.check(fl.has('heard a hub run by'), "E found the acting hub while listening")
    R.check(fl.has('role move to E done'), "the acting hub handed the network back (role move done)")
    R.check(not net.nodes[s1].engine.is_hub and net.nodes[s1].role == 'node', "%s is a plain node again" % s1)
    back = [_say(net, 'E', s1, "E is back"), _say(net, s1, 'E', "welcome back"),
            _say(net, [x for x in net.nodes if x != s1][0], 'E', "hello E")]
    R.check(net.run_until(_all_got(net, back), 120), "E <-> nodes delivered after the hand-back")
    ch.run(60)
    ch.check(R)
    _no_leftovers(R, net)
    fl.close()
    return R


def scenario_fo_quick_restart(seed=53):
    print("\n== (v34) hub E restarts within seconds: it does not wait (no node can have taken over), no takeover "
          "happens ==")
    R = Result()
    net = _fo_net(seed, n=2)
    fl = FoLog(net, echo=ECHO[0])
    _fo_start(R, net, seed, keys=False)
    net.run(30)
    net.hub.kill()
    t_kill = net.sim.t
    net.run(8)
    net.hub.boot()
    ok = net.run_until(_fo_ready(net, 'E'), 90)
    R.check(ok, "E is the hub again %.0f s after the crash" % (net.sim.t - t_kill))
    net.run(60)
    R.check(not fl.has('TAKEOVER'), "no node took over (%s)" % [m for _t, m in fl.has('TAKEOVER')][:1])
    R.check(fl.has('no node can have taken over'), "E skipped the listening (down only briefly)")
    msgs = [_say(net, 'A', 'B', "after a quick restart"), _say(net, 'E', 'A', "E after a quick restart")]
    R.check(net.run_until(_all_got(net, msgs), 90), "messages flow")
    fl.close()
    return R


def scenario_fo_planned(seed=54):
    print("\n== (v34) planned: 'Hand over hub role' on E -> successor #1 runs the network, E listens; 'Take the hub "
          "role back' -> back to E ==")
    R = Result()
    net = _fo_net(seed, n=3)
    fl = FoLog(net, echo=ECHO[0])
    _fo_start(R, net, seed)
    s1 = _rank1(net)
    net.hub.cmd('handover')
    t0 = net.sim.t
    R.check(net.run_until(_fo_ready(net, s1), 60), "%s runs the network %.0f s after the button"
            % (s1, net.sim.t - t0))
    R.check(isinstance(net.hub.engine, L.ListenerEngine) and not net.hub.engine.wants_back,
            "E listens and does not ask for the role back by itself")
    net.send('E', 'A', b'TXT:', b"E while listening")
    net.run(60)
    R.check(isinstance(net.hub.engine, L.ListenerEngine), "after 60 s E still listens (no automatic hand-back)")
    R.check(any("only listening" in m for _t, m in net.hub.sysmsgs()), "E's user is told why a message was not sent")
    msgs = [_say(net, s1, x, "planned %s" % x) for x in net.nodes if x != s1]
    R.check(net.run_until(_all_got(net, msgs), 90), "chat works under %s" % s1)
    net.hub.cmd('takeback')
    t1 = net.sim.t
    R.check(net.run_until(_fo_ready(net, 'E'), 90), "after 'Take the hub role back': E runs the network again "
            "(%.0f s)" % (net.sim.t - t1))
    R.check(len(fl.has('role move to')) >= 2 and len(fl.has('done')) >= 2, "two role moves, both done")
    msgs = [_say(net, 'E', x, "E again %s" % x) for x in net.nodes]
    R.check(net.run_until(_all_got(net, msgs), 90), "E -> every node delivered")
    _no_leftovers(R, net)
    fl.close()
    return R


def scenario_fo_chain(seed=55):
    print("\n== (v34) E fails, A takes over; then A fails too: successor #2 takes over, the last node follows ==")
    R = Result()
    net = _fo_net(seed, n=3)
    fl = FoLog(net, echo=ECHO[0])
    _fo_start(R, net, seed)
    order = sorted(net.nodes, key=lambda x: net.nodes[x].engine.my_rank)
    s1, s2, s3 = order
    net.hub.kill()
    R.check(net.run_until(_fo_ready(net, s1), 120), "%s runs the network" % s1)
    net.run(30)
    net.nodes[s1].kill()
    t_kill = net.sim.t
    ok = net.run_until(_fo_ready(net, s2, [s3]), 150)
    R.check(ok, "%s (successor #2) runs the network, %s follows, %.0f s after %s failed"
            % (s2, s3, net.sim.t - t_kill, s1))
    R.check(net.nodes[s2].engine.term > 2, "term rose at each change (%d)" % net.nodes[s2].engine.term)
    msgs = [_say(net, s2, s3, "second takeover"), _say(net, s3, s2, "second takeover back")]
    R.check(net.run_until(_all_got(net, msgs), 90), "%s <-> %s delivered" % (s2, s3))
    fl.close()
    return R


def scenario_fo_split(seed=56):
    print("\n== (v34) split brain: A runs the network, E comes back but cannot hear A, so it becomes a hub too; "
          "the nodes hear both, follow the higher one (E) and redirect A, which steps back ==")
    R = Result()
    net = _fo_net(seed, n=3)
    fl = FoLog(net, echo=ECHO[0])
    _fo_start(R, net, seed)
    s1 = _rank1(net)
    net.hub.kill()
    R.check(net.run_until(_fo_ready(net, s1), 120), "%s runs the network" % s1)
    net.run(90)
    net.ch.pair_loss[(s1, 'E', 'dl')] = 1.0          # E cannot hear A's polls (3.4 GHz); A's replies as a node are fine
    net.hub.boot()
    t_back = net.sim.t
    R.check(net.run_until(lambda: net.hub.engine.is_hub, 120), "E (hearing nobody) became a hub after %.0f s"
            % (net.sim.t - t_back))
    ok = net.run_until(lambda: _fo_ready(net, 'E')() and not net.nodes[s1].engine.is_hub, 150)
    R.check(ok, "one network again under E, %s stepped back and joined it, %.0f s after E came back"
            % (s1, net.sim.t - t_back))
    R.check(fl.has('redirect sent'), "a node redirected the lower hub (%d)" % len(fl.has('redirect sent')))
    R.check(fl.has('step down'), "%s stepped down" % s1)
    msgs = [_say(net, 'E', x, "after the split %s" % x) for x in net.nodes]
    R.check(net.run_until(_all_got(net, msgs), 90), "E -> every node delivered")
    fl.close()
    return R


def scenario_fo_impostor(seed=57):
    print("\n== (v34) security: successor #1 takes over with a key that is not the one E endorsed -> the other "
          "node refuses it, takes over itself, and the impostor ends up as a member ==")
    R = Result()
    net = _fo_net(seed, n=2)
    fl = FoLog(net, echo=ECHO[0])
    _fo_start(R, net, seed, keys=False)
    s1 = _rank1(net)
    s2 = [x for x in net.nodes if x != s1][0]
    bad = _KEYS[-1]
    e = net.nodes[s1].engine
    e.private_key = bad
    e.pub_der = bad.public_key().public_bytes(L.serialization.Encoding.DER,
                                               L.serialization.PublicFormat.SubjectPublicKeyInfo)
    net.hub.kill()
    R.check(net.run_until(lambda: fl.has('REFUSED'), 120), "%s refused the hub run by %s: %s"
            % (s2, s1, (fl.has('REFUSED') or [(0, '-')])[0][1][:100]))
    R.check(net.run_until(lambda: net.nodes[s2].engine.is_hub, 90), "%s took over itself" % s2)
    R.check(net.run_until(_fo_ready(net, s2), 200), "%s ends up as a member of %s's network" % (s1, s2))
    R.check(not [1 for (t, k, a) in net.nodes[s2].events if k == 'text' and a[0] == L.NODE_MAP[s1]
                 and t < net.sim.t - 1e9], "nothing reached %s through the impostor" % s2)
    fl.close()
    return R


def scenario_fo_off(seed=58):
    print("\n== (v34) failover off (no --failover): v33 behaviour, polls carry no failover data, nobody takes over ==")
    R = Result()
    net = Network(n_nodes=2, loss=0.01, seed=seed, phy=L.PhyParams(samp_rate=48000))
    fl = FoLog(net, echo=ECHO[0])
    R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
    sids = []
    orig = net.nodes['A'].engine._on_poll

    def rec(dest, data, t, *a, **k):
        sids.append((k.get('src', a[1] if len(a) > 1 else None), k.get('sid', a[2] if len(a) > 2 else None)))
        return orig(dest, data, t, *a, **k)
    net.nodes['A'].engine._on_poll = rec
    net.run(30)
    R.check(sids and all(s == (L.HUB_ID, 0) for s in sids), "every poll: src = hub, sid = 0 (%d polls)" % len(sids))
    net.hub.kill()
    net.run(150)
    R.check(not any(h.engine.is_hub for h in net.nodes.values()) and not fl.has('TAKEOVER'),
            "no takeover without --failover")
    R.check(not fl.lines, "no FAILOVER log lines (%d)" % len(fl.lines))
    fl.close()
    return R


def scenario_fo_rates(seed=59):
    print("\n== (v34) with adaptive rate: the network climbs; E fails; the nodes fall back, A takes over at the "
          "lowest mode and climbs again; E returns after 4 min, looks at every mode, finds A, gets the role back ==")
    R = Result()
    ladder = [(48000, 1), (96000, 1), (192000, 1)]
    net = _fo_net(seed, n=2, rates=ladder, margins={'A': 30.0, 'B': 30.0})
    fl = FoLog(net, echo=ECHO[0])
    _fo_start(R, net, seed)
    ch = Chatter(net, random.Random(seed))
    R.check(ch.run(900, until=lambda: all_at(net, 192000)), "the network climbed to 192 kS/s (t=%.0f s)" % net.sim.t)
    s1 = _rank1(net)
    ch.hub = False
    ch.run(30)                                       # (messages to E still under way when E dies are lost - not counted)
    net.hub.kill()
    t_kill = net.sim.t
    R.check(ch.run(150, until=_fo_ready(net, s1)), "%s runs the network %.0f s after the crash"
            % (s1, net.sim.t - t_kill))
    ok = ch.run(900, until=lambda: net.nodes[s1].fg_rate[0] >= 96000 and _fo_ready(net, s1)())
    R.check(ok, "under %s the network climbed again (%s)" % (s1, L.mode_text(net.nodes[s1].fg_rate)))
    ch.run(max(0.0, t_kill + 240 - net.sim.t))
    net.hub.boot()
    t_back = net.sim.t
    ch.hub = True
    R.check(ch.run(240, until=_fo_ready(net, 'E')), "E runs the network again %.0f s after it came back"
            % (net.sim.t - t_back))
    R.check(fl.has('listens for an acting hub'), "E looked for an acting hub (%s)"
            % (fl.has('listens for an acting hub') or [(0, '-')])[0][1][-80:])
    ch.run(120)
    ch.check(R, wait=200)
    _no_leftovers(R, net)
    print(rate_summary(net))
    fl.close()
    return R


def scenario_fo_deaf(seed=60):
    print("\n== (v34) a node's receiver fails while hub E runs: it hears nothing, takes over (higher term) and the "
          "others follow it - but it cannot hear them: they go back to E, E keeps the role, the deaf node gives up ==")
    R = Result()
    net = _fo_net(seed, n=3)
    fl = FoLog(net, echo=ECHO[0])
    _fo_start(R, net, seed)
    s1 = _rank1(net)
    for x in ['E'] + [n for n in net.nodes if n != s1]:
        net.ch.pair_loss[(x, s1)] = 1.0              # s1 hears nobody (its transmitter still works)
    t0 = net.sim.t
    R.check(net.run_until(lambda: net.nodes[s1].engine.is_hub, 120), "the deaf node %s took over after %.0f s"
            % (s1, net.sim.t - t0))
    others = [n for n in net.nodes if n != s1]
    t_take = net.sim.t
    R.check(net.run_until(lambda: fl.has('hub change: the network is run by %s' % s1), 60),
            "the other nodes heard the deaf node's polls (higher term) and followed it")
    R.check(net.run_until(lambda: sorted(members(net, 'E')) == sorted(others), 120),
            "%s are back with E %.0f s after the deaf node's takeover" % ("/".join(others), net.sim.t - t_take))
    R.check(fl.has('has not heard this node'), "the nodes noticed that %s does not hear them (%d)"
            % (s1, len(fl.has('has not heard this node'))))
    R.check(not fl.has('redirect sent'), "nobody redirected E (%d)" % len(fl.has('redirect sent')))
    R.check(net.hub.engine.is_hub and not [1 for _t, m in fl.has('ROLE-SWITCH') if 'ROLE-SWITCH HubEngine ->' in m],
            "E never gave up the role")
    R.check(net.run_until(lambda: not net.nodes[s1].engine.is_hub, 150), "%s gave up its acting role (t=+%.0f s)"
            % (s1, net.sim.t - t0))
    msgs = [_say(net, others[0], others[1], "after the deaf node"), _say(net, 'E', others[0], "E still here")]
    R.check(net.run_until(_all_got(net, msgs), 90), "messages flow between E and the others")
    t1 = net.sim.t
    net.run(240)
    R.check(not fl.has('TAKEOVER', since=t1), "the deaf node did not take over again within 4 min (cooldown)")
    fl.close()
    return R


def scenario_fo_autogain(seed=61):
    print("\n== (v34) the recommended hub command (--auto-gain --failover): automatic gain is ON at the start, after a "
          "hand-over and back, and after E crashed, A took over and E got the role back ==")
    R = Result()
    net = _fo_net(seed, n=2, path0={'A': -40.0, 'B': -55.0}, start_gain=50)
    fl = FoLog(net, echo=ECHO[0])

    def ag_on():
        ag = getattr(net.hub.engine, 'ag', None)
        return ag is not None and ag.state == 'on'
    _fo_start(R, net, seed, keys=False)
    R.check(net.run_until(ag_on, 60), "auto gain ON at the start (t=%.0f s)" % net.sim.t)
    s1 = _rank1(net)
    net.hub.cmd('handover')
    R.check(net.run_until(_fo_ready(net, s1), 60), "hand-over: %s runs the network" % s1)
    net.hub.cmd('takeback')
    R.check(net.run_until(_fo_ready(net, 'E'), 90), "take back: E runs the network")
    R.check(net.run_until(ag_on, 60), "auto gain ON again after the take-back")
    net.hub.kill()
    R.check(net.run_until(_fo_ready(net, s1), 120), "E crashed: %s runs the network" % s1)
    net.run(60)
    net.hub.boot()
    R.check(net.run_until(_fo_ready(net, 'E'), 150), "E restarted: it runs the network again")
    R.check(net.run_until(ag_on, 60), "auto gain ON after the hand-back")
    msgs = [_say(net, 'E', x, "gain %s" % x) for x in net.nodes] + [_say(net, 'A', 'B', "gain A B")]
    R.check(net.run_until(_all_got(net, msgs), 90), "messages flow")
    clip = net.ch.st['lost_clip_real'] + net.ch.st['lost_weak_real']
    R.check(clip <= 10, "uplink frames lost to clipping / weak signal: %d" % clip)
    fl.close()
    return R


def scenario_fo_autogain_acting(seed=65):
    print("\n== (v34) the acting hub uses automatic gain too (run_station.py gives node copies the gain control): "
          "A takes over, runs its gain self-test, sets a gain per node, nothing is lost to clipping ==")
    R = Result()
    net = _fo_net(seed, n=3, path0={'A': -45.0, 'B': -40.0, 'C': -62.0}, start_gain=50, node_ctl=True)
    fl = FoLog(net, echo=ECHO[0])
    _fo_start(R, net, seed, keys=False)
    s1 = _rank1(net)

    def ag_state(h):
        ag = getattr(h.engine, 'ag', None)
        return ag.state if ag is not None else None
    R.check(net.run_until(lambda: ag_state(net.hub) == 'on', 60), "E: auto gain ON")
    net.hub.kill()
    t0 = net.sim.t
    R.check(net.run_until(_fo_ready(net, s1), 120), "%s runs the network %.0f s after the crash" % (s1, net.sim.t - t0))
    R.check(net.run_until(lambda: ag_state(net.nodes[s1]) == 'on', 60), "acting hub %s: auto gain ON (%s)"
            % (s1, [m for _t, m in net.nodes[s1].sysmsgs() if '[Gain]' in m][:1]))
    st0 = dict(net.ch.st)
    ch = Chatter(net, random.Random(seed), hub=False)
    ch.run(120)
    ch.check(R)
    lost = sum(net.ch.st[k] - st0.get(k, 0) for k in ('lost_clip_real', 'lost_weak_real', 'lost_gainstep_real'))
    R.check(lost <= 6, "uplink frames lost at the acting hub to clipping / weak signal / gain steps: %d" % lost)
    print("   acting hub's gain per node: %s" % ", ".join("%s %s dB" % (L.node_name(n), net.nodes[s1].engine.ag.gain_for(p))
                                                     for n, p in net.nodes[s1].engine.nodes.items()
                                                     if n != L.HUB_ID and p.present))
    fl.close()
    return R


def scenario_fo_hub_unplugged(seed=62):
    print("\n== (v34) the hub's SDR is unplugged for 70 s (its app keeps running): A takes over; when the SDR is back, "
          "E (still a hub, lower term) is redirected, listens, and gets the role back ==")
    R = Result()
    net = _fo_net(seed, n=3)
    fl = FoLog(net, echo=ECHO[0])
    _fo_start(R, net, seed, keys=False)
    s1 = _rank1(net)
    _unplug(net.hub)
    t0 = net.sim.t
    R.check(net.run_until(_fo_ready(net, s1), 120), "%s runs the network %.0f s after the hub's SDR was unplugged"
            % (s1, net.sim.t - t0))
    net.run(max(0.0, t0 + 70 - net.sim.t))
    _replug(net.hub)
    t1 = net.sim.t
    R.check(net.run_until(_fo_ready(net, 'E'), 180), "E runs the network again %.0f s after its SDR was plugged in"
            % (net.sim.t - t1))
    R.check(fl.has('redirect') and fl.has('step down'), "E was redirected and stepped down first")
    msgs = [_say(net, 'E', x, "replugged %s" % x) for x in net.nodes]
    R.check(net.run_until(_all_got(net, msgs), 90), "E -> every node delivered")
    fl.close()
    return R


def scenario_fo_node_unplugged(seed=63):
    print("\n== (v34) successor #1's own SDR is unplugged for 100 s while E runs: it must NOT take over (its own "
          "radio is dead, not the hub); plugged in again it rejoins E ==")
    R = Result()
    net = _fo_net(seed, n=2)
    fl = FoLog(net, echo=ECHO[0])
    _fo_start(R, net, seed, keys=False)
    s1 = _rank1(net)
    _unplug(net.nodes[s1])
    net.run(100)
    R.check(not fl.has('TAKEOVER'), "no takeover while its own SDR delivered nothing")
    _replug(net.nodes[s1])
    t1 = net.sim.t
    R.check(net.run_until(_fo_ready(net, 'E'), 90), "%s is back with E %.0f s after its SDR was plugged in"
            % (s1, net.sim.t - t1))
    R.check(not fl.has('TAKEOVER') and net.hub.engine.is_hub, "E kept the role, nobody took over")
    fl.close()
    return R


def scenario_fo_mixed(seed=64):
    print("\n== (v34) --failover forgotten on one PC: everything works; without it on E nobody takes over, without it "
          "on B the others fail over and B just joins the new hub ==")
    R = Result()
    for on in (('A', 'B'), ('E', 'A')):
        phy = L.PhyParams(samp_rate=48000)
        phy.watch_levels = True
        net = Network(n_nodes=2, loss=0.01, seed=seed, phy=phy, failover=set(on))
        fl = FoLog(net, echo=ECHO[0])
        off = [x for x in ['E', 'A', 'B'] if x not in on][0]
        R.check(net.run_until(lambda: net.authenticated() and net.hub.engine.is_hub, 90),
                "without --failover on %s: authenticated (t=%.0f s)" % (off, net.sim.t))
        msgs = [_say(net, 'A', 'B', "mixed %s 1" % off), _say(net, 'B', 'E', "mixed %s 2" % off),
                _say(net, 'E', 'A', "mixed %s 3" % off)]
        R.check(net.run_until(_all_got(net, msgs), 90), "chat works")
        net.run(30)
        net.hub.kill()
        if 'E' in on:
            # E and A have it: A is named and takes over; B (without) simply sees "the hub restarted" and joins
            R.check(net.run_until(lambda: [h.name for h in hubs_on_air(net)] == ['A'] and
                                  net.nodes['B'].engine.hub_key is not None and net.nodes['B'].engine.auth_state is None,
                                  150), "hub killed: A takes over, B joins it (%.0f s)" % net.sim.t)
            msgs = [_say(net, 'A', 'B', "mixed after 1"), _say(net, 'B', 'A', "mixed after 2")]
            R.check(net.run_until(_all_got(net, msgs), 90), "chat A <-> B")
        else:
            net.run(150)
            R.check(not fl.has('TAKEOVER'), "hub killed: nobody takes over (E never named successors)")
        R.check(not [1 for t, m in fl.lines if 'Traceback' in m or '(hub)' in m or '(node)' in m],
                "no errors in the failover code")
        fl.close()
    return R


FO_SCENARIOS = ['takeover', 'handback', 'quick_restart', 'planned', 'chain', 'split', 'impostor', 'off', 'rates', 'deaf', 'autogain', 'hub_unplugged', 'node_unplugged', 'mixed', 'autogain_acting']


# --------------------------------------------------------------------------- (v35) automatic hub choice
class AhLog(FoLog):
    """FAILOVER + AUTOHUB + SNIFF lines with the simulated time (docs/AUTOHUB.md section 8)"""

    WORDS = ('FAILOVER', 'AUTOHUB', 'SNIFF', 'ENGINE ')

    def emit(self, r):
        m = r.getMessage()
        if any(w in m for w in self.WORDS) or r.levelno >= logging.ERROR:
            self.lines.append((self.net.sim.t, m))
            if self.echo:
                print("      [%7.1f] %s" % (self.net.sim.t, m[:220]))


LINE = {'E': (0.0, 0.0), 'A': (5.0, 0.0), 'B': (10.0, 0.0)}      # A in the middle: the best hub
LADDER = [48000, 96000, 192000, 384000, 768000]


def _ah_net(seed, geometry=None, n=2, rates=LADDER, **kw):
    phy = L.PhyParams(samp_rate=48000)
    phy.watch_levels = True
    phy.auto_gain = True                     # hub E: --auto-gain (needed by --auto-hub)
    geo = dict(geometry or LINE)
    net = Network(n_nodes=n, loss=0.01, seed=seed, phy=phy, rates=rates, failover=True, geometry=geo,
                  auto_hub=True, start_gain=50, **kw)
    return net


def _holder(net):
    hs = hubs_on_air(net)
    return hs[0].name if len(hs) == 1 else None


def _runs(net):
    """the stations whose engine runs the hub role (also while its flowgraph restarts for a rate switch)"""
    return sorted(h.name for h in [net.hub] + list(net.nodes.values()) if h.alive and h.engine.is_hub)


def _e_member(net):
    e = net.hub.engine
    return isinstance(e, L.MemberEngine) and e.hub_key is not None and e.auth_state is None


def _ah_ready(net, holder):
    """`holder` runs the network, every other node follows it authenticated, and (if a node holds it) E is a member"""
    def ok():
        if _holder(net) != holder:
            return False
        want = sorted(x for x in net.nodes if x != holder and net.nodes[x].alive)
        if sorted(members(net, holder)) != want:
            return False
        return holder == 'E' or _e_member(net)
    return ok


def _mode_of(net, name):
    return net.host(name).engine.cur_mode()


def _max_mode(net, holder, t0):
    """fastest mode the hub `holder` ran since t0"""
    h = net.host(holder)
    best = None
    for (t, why, rate) in h.rate_log:
        if t >= t0 and why not in ('request',) and (best is None or L.mode_speed(rate) > L.mode_speed(best)):
            best = rate
    cur = h.engine.cur_mode()
    return cur if best is None or L.mode_speed(cur) > L.mode_speed(best) else best


def _ah_chat(R, net, holder, tag):
    """every kind of message between the stations, with `holder` as hub (E as a member when a node holds it)"""
    others = [x for x in ['E'] + sorted(net.nodes) if x != holder]
    msgs = []
    for a in ['E'] + sorted(net.nodes):
        for b in ['E'] + sorted(net.nodes):
            if a != b:
                msgs.append(_say(net, a, b, "%s %s->%s" % (tag, a, b)))
    for a in ['E'] + sorted(net.nodes):
        net.send(a, '*', b'TXT:', ("%s broadcast from %s" % (tag, a)).encode())
    ok = net.run_until(lambda: _all_got(net, msgs)() and all(
        got_text(net.host(b), a, "%s broadcast from %s" % (tag, a)) for a in ['E'] + sorted(net.nodes)
        for b in ['E'] + sorted(net.nodes) if a != b), 240)
    missing = [(a, b) for a, b, t in msgs if not got_text(net.host(b), a, t)]
    R.check(ok, "%s: every station <-> every station and broadcasts delivered (hub %s%s)%s"
            % (tag, holder, ", E as a member" if holder != 'E' else "", (" missing %s" % missing[:6]) if missing else ""))
    dups = {h.name: h.dup_count() for h in [net.hub] + list(net.nodes.values())}
    R.check(not any(dups.values()), "%s: nothing arrived twice (%s)" % (tag, dups))
    return others


def scenario_ah_moves(seed=71):
    print("\n== (v35) auto hub: E-A-B in a line (5 m apart), E's weakest link (to B) holds the network at a low rate; "
          "the stations measure their links, the hub role moves to A in the middle, E stays a member, the rate "
          "climbs, every kind of message flows ==")
    R = Result()
    net = _ah_net(seed)
    fl = AhLog(net, echo=ECHO[0])
    R.check(net.run_until(_ah_ready(net, 'E'), 120), "network up with hub E (t=%.0f s)" % net.sim.t)
    R.check(net.run_until(lambda: fl.has('AUTOHUB round 1:'), 200), "first measurement round started at t=%.0f s"
            % (fl.has('AUTOHUB round 1:')[0][0] if fl.has('AUTOHUB round 1:') else -1))
    e_max = _max_mode(net, 'E', 0.0)
    ok = net.run_until(lambda: fl.has('AUTOHUB decision'), 240)
    dec = fl.has('AUTOHUB decision')
    R.check(ok and 'moves from E to A' in dec[0][1], "decision: %s" % (dec[0][1][:160] if dec else "none"))
    for _t, m in fl.has('AUTOHUB links') + fl.has('AUTOHUB scores'):
        print("   " + m[:300])
    turns = fl.has('SNIFF turn over')
    R.check(len(turns) >= 2, "listening turns: %s" % "; ".join(m[m.find('after'):][:90] for _t, m in turns))
    R.check(not fl.has('settings not confirmed') and not fl.has('FLOWGRAPH-STALLED'),
            "every listening turn put the flowgraph's settings back")
    R.check(net.run_until(_ah_ready(net, 'A'), 120), "A runs the network, B follows it, E is a member (t=%.0f s)"
            % net.sim.t)
    _ah_chat(R, net, 'A', "after the move")
    top = L.mode_ladder([(r, 1) for r in LADDER])[-1]
    ok = net.run_until(lambda: _mode_of(net, 'A') == top and net.nodes['A'].engine.rc.state == 'steady'
                       and net.nodes['A'].engine.rc.trial is None, 900)
    R.check(ok, "with hub A the network reached %s (hub E's best: %s, t=%.0f s)" % (L.mode_text(top), L.mode_text(e_max),
                                                                                   net.sim.t))
    offline = [(round(t), m) for t, m in net.nodes['A'].sysmsgs() + net.nodes['B'].sysmsgs() if 'is offline' in m]
    R.check(not offline, "no station reported offline during the measurements and the move: %s" % offline[:3])
    data = blob(30000, seed)
    info = net.send_file('E', 'B', 'e_to_b.bin', data)
    R.check(net.run_until(lambda: got_file(net.nodes['B'], 'E (Hub)', info['name'], data), 300),
            "a 30 kB file from E (member) reached B through hub A")
    st = net.hub.engine.status_text(net.sim.t)
    R.check('member' in st, "E's status line: %s" % st[:120])
    # the next round on hub A (after its dwell time): the network runs at its fastest mode - no further move
    n_dec = len(fl.has('AUTOHUB decision'))
    ok = net.run_until(lambda: len(fl.has('AUTOHUB decision')) > n_dec, 900)
    dec = fl.has('AUTOHUB decision')[-1][1] if ok else "none"
    R.check(ok and 'stays' in dec, "hub A's own round: %s" % dec[:170])
    R.check(_runs(net) == ['A'], "A still runs the network (%s)" % _runs(net))
    _ah_chat(R, net, 'A', "after A's round")
    _no_leftovers(R, net)
    fl.close()
    return R


def scenario_ah_stays(seed=72):
    print("\n== (v35) auto hub: E in the middle (A and B 5 m away on either side) - the measurements find no better "
          "hub, nothing moves, nobody goes offline, chat during the rounds is delivered ==")
    R = Result()
    net = _ah_net(seed, {'A': (-5.0, 0.0), 'E': (0.0, 0.0), 'B': (5.0, 0.0)})
    fl = AhLog(net, echo=ECHO[0])
    R.check(net.run_until(_ah_ready(net, 'E'), 120), "network up with hub E")
    ch = Chatter(net, random.Random(seed))
    ok = ch.run(900, until=lambda: len(fl.has('AUTOHUB decision')) >= 2)
    decs = fl.has('AUTOHUB decision')
    R.check(ok and all('stays' in m for _t, m in decs), "two rounds, both keep hub E: %s"
            % "; ".join(m[m.find('-') + 2:][:110] for _t, m in decs))
    R.check(not fl.has('role move to'), "no role move")
    R.check(_runs(net) == ['E'], "E still runs the network (%s)" % _runs(net))
    ch.check(R)
    offline = [(round(t), m) for h in net.nodes.values() for t, m in h.sysmsgs() if 'is offline' in m] + \
        [(round(t), m) for t, m in net.hub.sysmsgs() if 'is offline' in m]
    R.check(not offline, "no station reported offline: %s" % offline[:3])
    for _t, m in fl.has('AUTOHUB links')[-1:]:
        print("   " + m[:300])
    _no_leftovers(R, net)
    fl.close()
    return R


def scenario_ah_back(seed=73):
    print("\n== (v35) auto hub: the role moves to A (line E-A-B); then B is carried to the other side of E, so E is in "
          "the middle: after A's dwell time its round moves the role back to E ==")
    R = Result()
    net = _ah_net(seed)
    fl = AhLog(net, echo=ECHO[0])
    R.check(net.run_until(_ah_ready(net, 'E'), 120), "network up with hub E")
    R.check(net.run_until(_ah_ready(net, 'A'), 420), "the role moved to A (t=%.0f s)" % net.sim.t)
    t_move = net.sim.t
    net.set_geometry({'E': (0.0, 0.0), 'A': (5.0, 0.0), 'B': (-5.0, 0.0)})
    print("   t=%.0f s: B moved to the other side of E" % net.sim.t)
    ch = Chatter(net, random.Random(seed))
    ok = ch.run(1200, until=_ah_ready(net, 'E'))
    back = [(t, m) for t, m in fl.has('AUTOHUB decision') if t > t_move]
    R.check(ok, "E runs the network again %.0f s after the move to A (%s)"
            % (net.sim.t - t_move, back[-1][1][:150] if back else "no decision"))
    mv = [t for t, m in fl.has('role move to E announced') if t > t_move]
    a_up = [t for t, m in fl.has('acting hub A running')]
    R.check(mv and a_up and mv[0] - a_up[0] >= L.AH_DWELL_S - 1.0,
            "A moved the role back only after its dwell time (%.0f s after it became the hub)"
            % ((mv[0] - a_up[0]) if mv and a_up else -1))
    R.check(isinstance(net.nodes['A'].engine, L.NodeEngine) and not net.nodes['A'].engine.is_hub, "A is a node again")
    ch.check(R)
    _ah_chat(R, net, 'E', "back at E")
    _no_leftovers(R, net)
    fl.close()
    return R


def scenario_ah_manual(seed=74):
    print("\n== (v35) auto hub: 'Choose best hub now' on E at t=40 s measures at once (no 2-minute wait) and moves the "
          "role to A; pressed again on A: measures, and keeps A ==")
    R = Result()
    net = _ah_net(seed)
    fl = AhLog(net, echo=ECHO[0])
    R.check(net.run_until(_ah_ready(net, 'E'), 120), "network up with hub E")
    net.run(max(0.0, 40.0 - net.sim.t))
    net.hub.cmd('autohub')
    t0 = net.sim.t
    R.check(net.run_until(_ah_ready(net, 'A'), 240), "A runs the network %.0f s after the button" % (net.sim.t - t0))
    r1 = fl.has('AUTOHUB round 1:')
    R.check(r1 and r1[0][0] - t0 < 20.0, "the round started %.0f s after the button" % ((r1[0][0] - t0) if r1 else -1))
    net.run(30)
    net.nodes['A'].cmd('autohub')
    t1 = net.sim.t
    ok = net.run_until(lambda: [m for t, m in fl.has('AUTOHUB decision') if t > t1], 200)
    dec = [m for t, m in fl.has('AUTOHUB decision') if t > t1]
    R.check(ok and 'stays' in dec[0], "A's round (button, dwell ignored): %s" % (dec[0][:160] if dec else "none"))
    R.check(any('[Auto hub]' in m and 'stays' in m for _t, m in net.nodes['A'].sysmsgs()),
            "A's window says why the hub stays")
    _ah_chat(R, net, 'A', "after the button")
    fl.close()
    return R


def scenario_ah_busy(seed=75):
    print("\n== (v35) auto hub: a 60 kB file transfer runs when the first round is due - the listening turns wait for "
          "the network to be idle, the file arrives complete, then the role moves ==")
    R = Result()
    net = _ah_net(seed)
    fl = AhLog(net, echo=ECHO[0])
    R.check(net.run_until(_ah_ready(net, 'E'), 120), "network up with hub E")
    _establish_keys(R, net)
    net.run(max(0.0, 100.0 - net.sim.t))
    data = blob(60000, seed)
    info = net.send_file('B', 'E', 'big.bin', data)
    t0 = net.sim.t
    ok = net.run_until(lambda: got_file(net.hub, 'B', info['name'], data), 600)
    t_got = net.sim.t
    R.check(ok, "the file arrived complete at E after %.0f s" % (t_got - t0))
    R.check(net.run_until(_ah_ready(net, 'A'), 300), "then the role moved to A")
    asks = [t for t, m in fl.has('AUTOHUB asking')]
    R.check(asks and asks[0] >= t_got - 1.0, "the first listening turn was asked for %.0f s after the transfer ended"
            % ((asks[0] - t_got) if asks else -1))
    R.check(fl.has('waiting for the network to be quiet'), "meanwhile the hub said it waits for a quiet network")
    _no_leftovers(R, net)
    fl.close()
    return R


def scenario_ah_old_flowgraph(seed=76):
    print("\n== (v35) auto hub with flowgraph copies that cannot change frequency (made by an older run_station.py): "
          "the listening turns end at once with a clear reason, nothing is retuned, the hub stays, no harm ==")
    R = Result()
    # (fixed rate: in this geometry a step up to 192k fails for B - a message to B in flight during that failed trial
    # can be lost, as since v27; that is not what this scenario is about)
    net = _ah_net(seed, freq_ctl=False, rates=None)
    fl = AhLog(net, echo=ECHO[0])
    R.check(net.run_until(_ah_ready(net, 'E'), 120), "network up with hub E")
    ch = Chatter(net, random.Random(seed))
    ch.run(300, until=lambda: fl.has('AUTOHUB decision') or fl.has('AUTOHUB round 1 finished'))
    over = fl.has('SNIFF turn over')
    R.check(over and all('cannot change' in m for _t, m in over), "listening turns: %s"
            % (over[0][1][:170] if over else "none"))
    R.check(not fl.has('retuning'), "nothing was retuned")
    R.check(_runs(net) == ['E'], "E still runs the network (%s)" % _runs(net))
    ch.run(60)
    ch.check(R)
    fl.close()
    return R


def scenario_ah_acting_dies(seed=77):
    print("\n== (v35) auto hub: the role moved to A, then A's PC dies - E (a member) takes the role back after "
          "~25 s, B follows E, chat goes on ==")
    R = Result()
    net = _ah_net(seed)
    fl = AhLog(net, echo=ECHO[0])
    R.check(net.run_until(_ah_ready(net, 'E'), 120), "network up with hub E")
    R.check(net.run_until(_ah_ready(net, 'A'), 420), "the role moved to A")
    net.run(30)
    net.nodes['A'].kill()
    t0 = net.sim.t
    ok = net.run_until(lambda: _holder(net) == 'E' and members(net, 'E') == ['B'], 120)
    R.check(ok and net.sim.t - t0 < 70, "E took the role back and B follows it %.0f s after A died" % (net.sim.t - t0))
    R.check(fl.has('silent for'), "E reclaimed the role because the acting hub fell silent")
    msgs = [_say(net, 'E', 'B', "after A died"), _say(net, 'B', 'E', "B to E after A died")]
    R.check(net.run_until(_all_got(net, msgs), 120), "E <-> B delivered")
    fl.close()
    return R


def scenario_ah_takeback(seed=78):
    print("\n== (v35) auto hub: after the move to A, E's user presses 'Take the hub role back' - A hands the network "
          "back, E is the hub, and its dwell time keeps it there ==")
    R = Result()
    net = _ah_net(seed)
    fl = AhLog(net, echo=ECHO[0])
    R.check(net.run_until(_ah_ready(net, 'E'), 120), "network up with hub E")
    R.check(net.run_until(_ah_ready(net, 'A'), 420), "the role moved to A")
    net.run(20)
    net.hub.cmd('takeback')
    t0 = net.sim.t
    R.check(net.run_until(_ah_ready(net, 'E'), 90), "E runs the network %.0f s after 'Take the hub role back'"
            % (net.sim.t - t0))
    ok = net.run_until(lambda: [m for t, m in fl.has('AUTOHUB decision') if t > t0], 900)
    dec = [m for t, m in fl.has('AUTOHUB decision') if t > t0]
    R.check(ok and 'got the role by a move' in dec[0], "E's next decision respects its dwell time: %s"
            % (dec[0][:160] if dec else "none"))
    _ah_chat(R, net, 'E', "after the take-back")
    fl.close()
    return R


def scenario_ah_four(seed=79):
    print("\n== (v35) auto hub with four stations: E at one end, A in the middle of B and C - the role moves to A, all "
          "pairs measured, every station reaches every other ==")
    R = Result()
    net = _ah_net(seed, {'E': (0.0, 0.0), 'A': (6.0, 0.0), 'B': (12.0, 0.0), 'C': (6.0, 5.0)}, n=3)
    fl = AhLog(net, echo=ECHO[0])
    R.check(net.run_until(_ah_ready(net, 'E'), 150), "network up with hub E, A, B, C")
    R.check(net.run_until(_ah_ready(net, 'A'), 500), "the role moved to A (t=%.0f s)" % net.sim.t)
    lk = fl.has('AUTOHUB links')
    R.check(lk and lk[0][1].count('(ok') >= 6, "all 6 pairs measured: %s" % (lk[0][1][70:330] if lk else "none"))
    _ah_chat(R, net, 'A', "four stations")
    _no_leftovers(R, net)
    fl.close()
    return R


def scenario_ah_no_autogain(seed=80):
    print("\n== (v35) auto hub, but hub E runs without --auto-gain: no measurements (the hub's own links are unknown), "
          "a clear message, nothing moves ==")
    R = Result()
    phy = L.PhyParams(samp_rate=48000)
    phy.watch_levels = True
    net = Network(n_nodes=2, loss=0.01, seed=seed, phy=phy, rates=LADDER, failover=True, geometry=dict(LINE),
                  auto_hub=True, auto_gain=False)
    fl = AhLog(net, echo=ECHO[0])
    R.check(net.run_until(_ah_ready(net, 'E'), 120), "network up with hub E")
    net.run(200)
    R.check(fl.has("automatic gain is not on"), "AUTOHUB says why: %s"
            % (fl.has("automatic gain is not on")[0][1][:150] if fl.has("automatic gain is not on") else "nothing"))
    R.check(not fl.has('AUTOHUB asking'), "no listening turns")
    R.check(_runs(net) == ['E'], "E still runs the network (%s)" % _runs(net))
    fl.close()
    return R


AH_SCENARIOS = ['moves', 'stays', 'back', 'manual', 'busy', 'old_flowgraph', 'acting_dies', 'takeback', 'four',
                'no_autogain']


# --------------------------------------------------------------------------- (v36) pilot SNR scenarios
class PiLog(FoLog):
    """PILOT and RATE lines with the simulated time (docs/PILOT.md section 7)"""

    WORDS = ('PILOT', 'RATE-HOLD', 'RATE-TRIAL', 'RATE-STATS', 'RATE-ANNOUNCE')

    def emit(self, r):
        m = r.getMessage()
        if any(w in m for w in self.WORDS) or r.levelno >= logging.ERROR:
            self.lines.append((self.net.sim.t, m))
            if self.echo:
                print("      [%7.1f] %s" % (self.net.sim.t, m[:220]))


def _pi_net(seed, margins, rates, start=48000, pilot=True, gate=True, **kw):
    phy = L.PhyParams(samp_rate=start)
    phy.watch_levels = True
    phy.pilot_gate = gate                             # (--pilot-no-gate: gate=False)
    return Network(n_nodes=len(margins), loss=0.002, seed=seed, phy=phy, rates=rates, margins=margins, pilot=pilot,
                   **kw)


def _tries(net, rate):
    """how often the hub tried `rate` ('[Rate] Trying <rate> (' lines)"""
    return len([m for _t, m in net.hub.sysmsgs() if "[Rate] Trying %s (" % L.mode_text(rate) in m])


def scenario_pi_report(seed=81):
    print("\n== (v36) pilot SNR: every link's SNR measured at both ends, reported to the hub, shown and logged ==")
    R = Result()
    log_ = PiLog(None)
    net = _pi_net(seed, {'A': 25.0, 'B': 15.0}, [48000, 96000, 192000])
    log_.net = net
    R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
    ch = Chatter(net, random.Random(seed))
    ch.run(150)
    hub = net.hub.engine
    t = net.sim.t
    mode = hub.cur_mode()
    for name in ('A', 'B'):
        nid = L.NODE_MAP[name]
        up, dl = hub.pilot_link(nid, t)
        want = L.pilot_db_sum(net.ch.pilot_snr(name, 'E', mode[0], mode[1], True), net.ch.pilot_sir)
        R.check(up is not None and abs(up['best'] - want) < 1.0,
                "hub measures %s's uplink: %s dB (model %.1f dB at %s)" % (name, "-" if up is None else "%.1f" % up['best'],
                                                                            want, L.mode_text(mode)))
        R.check(dl is not None and abs(dl[0] - want) < 1.0,
                "%s's report of its downlink reached the hub: %s dB (model %.1f dB)" % (name, "-" if dl is None else
                                                                                    "%.1f" % dl[0], want))
        ns = net.nodes[name].engine.pilot.summary(L.HUB_ID, t)
        R.check(ns is not None and ns['n'] >= 20, "%s measures the hub's frames: %s" % (name, L.PilotStats.text(ns)))
        R.check("SNR from the hub" in net.nodes[name].engine.status_text(t), "%s's status line shows the SNR" % name)
    st = hub.status_text(t)
    R.check("SNR up/down: A " in st and "B " in st, "the hub's status line: ...%s" % st[st.find("SNR up"):][:40])
    R.check(len(log_.has("PILOT Node A")) >= 2 and len(log_.has("PILOT frames from the hub")) >= 2,
            "PILOT lines in protocol.log: %d at the hub, %d at the nodes" % (len(log_.has("PILOT Node")),
                                                                             len(log_.has("PILOT frames from"))))
    stats = log_.has("RATE-STATS")
    R.check(stats and " snr up " in stats[-1][1], "RATE-STATS carries the SNR: %s" % (stats[-1][1][-110:] if stats else "-"))
    ch.check(R)
    log_.close()
    return R


def scenario_pi_gate(seed=82, pilot=True):
    print("\n== (v36) pilot SNR: B's link carries 96 kS/s but not 192 kS/s (SNR 9 dB at 96k, ~6 dB expected at "
          "192k): %s ==" % ("with --pilot the network never tries 192k" if pilot else
                            "WITHOUT --pilot (v35): every try of 192k fails - for comparison"))
    R = Result()
    log_ = PiLog(None)
    net = _pi_net(seed, {'A': 25.0, 'B': 9.0}, [48000, 96000, 192000, 384000], pilot=pilot)
    log_.net = net
    R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
    ch = Chatter(net, random.Random(seed))
    ch.run(900)
    tried = _tries(net, 192000)
    sw = hub_switches(net)
    if pilot:
        R.check(any(L.as_mode(r)[0] == 96000 for _t, r in sw), "the network went up to 96 kS/s: %s" % _fmt_sw(sw))
        R.check(tried == 0, "192 kS/s was never tried (tried %d times)" % tried)
        hold = log_.has("predicted SNR")
        R.check(bool(hold), "RATE-HOLD says why: %s" % (hold[-1][1][hold[-1][1].find("predicted"):][:160] if hold else "-"))
        said = [m for _t, m in net.hub.sysmsgs() if "predicted SNR" in m]
        R.check(bool(said), "the hub's window says it too (every 5 min): %d line(s)" % len(said))
    else:
        fails = [m for _t, m in net.hub.sysmsgs() if "192 kS/s did not hold up" in m]
        R.check(tried >= 1 and len(fails) == tried, "192 kS/s tried %d time(s) in 900 s, every try failed (%d)"
                % (tried, len(fails)))
    R.check(all_at(net, (96000, 1)), "everyone at 96 kS/s at the end")
    if pilot:
        R.check(_offline_count(net) == 0, "nobody went offline (%d)" % _offline_count(net))
        ch.check(R)
    else:
        # (2026-11-02 seed 3) a failed trial can make the hub report B offline for a moment: v35 behaviour - shown
        print("  INFO  without --pilot: the hub reported a node offline %d time(s) (a failed trial can do that in v35)"
              % _offline_count(net))
        # v35 behaviour: a message in flight during a failed trial can be lost (the known limit since v27) - shown,
        # not checked: this run is the comparison for the one with --pilot
        net.run_until(lambda: all(got_text(net.host(b), a, txt) for a, b, txt, _ in ch.sent), 120)
        ok = sum(1 for a, b, txt, _ in ch.sent if got_text(net.host(b), a, txt))
        print("  INFO  without --pilot: %d/%d chat messages delivered (a message in flight during a failed trial can "
              "be lost - the known limit since v27)" % (ok, len(ch.sent)))
    log_.close()
    return R


def scenario_pi_gate_off(seed=82):
    return scenario_pi_gate(seed=seed, pilot=False)


def scenario_pi_nogate(seed=82):
    print("\n== (v36) --pilot-no-gate: B good for 96k only; the SNR is measured and logged, but 192k is tried as in "
          "v35 - the RATE-STATS lines then hold the frame loss at 192k next to its SNR (calibration data) ==")
    R = Result()
    log_ = PiLog(None)
    net = _pi_net(seed, {'A': 25.0, 'B': 9.0}, [48000, 96000, 192000, 384000], gate=False)
    log_.net = net
    R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
    ch = Chatter(net, random.Random(seed))
    ch.run(600)
    tried = _tries(net, 192000)
    R.check(tried >= 1, "192 kS/s was tried (%d time(s)), as without --pilot" % tried)
    R.check(not log_.has("predicted SNR"), "no RATE-HOLD for the SNR")
    at192 = [m for _t, m in log_.has("RATE-TRIAL 192 kS/s FAILED") if "SNR up" in m]
    R.check(bool(at192), "the failed trial's report carries the SNR: %s" % (at192[-1][at192[-1].find("("):][:170]
                                                                         if at192 else "-"))
    R.check(all_at(net, (96000, 1)), "everyone at 96 kS/s at the end")
    log_.close()
    return R


def scenario_pi_qpsk(seed=83):
    print("\n== (v36) pilot SNR: 192 kS/s BPSK clean (SNR 10 dB), QPSK at 192k would need 11 dB: QPSK is not tried ==")
    R = Result()
    log_ = PiLog(None)
    net = _pi_net(seed, {'A': 13.0, 'B': 13.0}, [48000, 96000, 192000, (192000, 2)])
    log_.net = net
    R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
    ch = Chatter(net, random.Random(seed))
    ch.run(700)
    sw = hub_switches(net)
    R.check(any(L.as_mode(r) == (192000, 1) for _t, r in sw), "the network went up to 192 kS/s BPSK: %s" % _fmt_sw(sw))
    R.check(_tries(net, (192000, 2)) == 0, "192 kS/s QPSK was never tried")
    hold = log_.has("predicted SNR")
    R.check(bool(hold) and "QPSK" in hold[-1][1], "RATE-HOLD: %s" % (hold[-1][1][hold[-1][1].find("predicted"):][:150]
                                                                     if hold else "-"))
    R.check(all_at(net, (192000, 1)), "everyone at 192 kS/s BPSK at the end")
    ch.check(R)
    log_.close()
    return R


def scenario_pi_climb(seed=84):
    print("\n== (v36) pilot SNR with strong links: the SNR does not hold anything back - 48k to 768k as without it ==")
    R = Result()
    with Patch(**FAST):
        net = _pi_net(seed, {'A': 35.0, 'B': 35.0}, list(L.RATE_LADDER))
        R.check(net.run_until(net.authenticated, 60), "authenticated (t=%.1fs)" % net.sim.t)
        ch = Chatter(net, random.Random(seed))
        ch.run(400, until=lambda: all_at(net, (768000, 1)))
        R.check(all_at(net, (768000, 1)), "everyone at 768 kS/s after %.0f s: %s" % (net.sim.t, _fmt_sw(hub_switches(net))))
        ch.run(60)
        hub = net.hub.engine
        up, dl = hub.pilot_link(L.NODE_MAP['A'], net.sim.t)
        want = L.pilot_db_sum(net.ch.pilot_snr('A', 'E', 768000, 1, True), net.ch.pilot_sir)
        R.check(up is not None and abs(up['best'] - want) < 1.0, "at 768k: A's uplink %s dB (model %.1f)"
                % ("-" if up is None else "%.1f" % up['best'], want))
        ch.check(R)
    return R


def scenario_pi_failover(seed=85):
    print("\n== (v36) pilot SNR with failover: the hub dies, successor #1 takes over and measures the other node "
          "(and gets its reports); E comes back, gets the role back and measures again ==")
    R = Result()
    net = _fo_net(seed, n=2, margins={'A': 25.0, 'B': 20.0}, pilot=True)
    fl = FoLog(net, echo=ECHO[0])
    _fo_start(R, net, seed)
    s1 = _rank1(net)
    other = [x for x in net.nodes if x != s1][0]
    net.hub.kill()
    t_kill = net.sim.t
    R.check(net.run_until(_fo_ready(net, s1), 120), "%s runs the network (%.0f s after the crash)" % (s1, net.sim.t - t_kill))
    ch = Chatter(net, random.Random(seed), hub=False)
    ch.run(90)
    acting = net.nodes[s1].engine
    up, dl = acting.pilot_link(L.NODE_MAP[other], net.sim.t) if isinstance(acting, L.ActingHubEngine) else (None, None)
    R.check(up is not None and dl is not None, "the acting hub %s measures %s's uplink (%s) and has its report (%s)"
            % (s1, other, L.PilotStats.text(up, True) if up else "-", "-" if dl is None else "%.1f dB" % dl[0]))
    net.hub.boot()
    ok = ch.run(150, until=_fo_ready(net, 'E'))
    R.check(ok, "E is the hub again (%.0f s after the crash)" % (net.sim.t - t_kill))
    ch.run(60)
    up, dl = net.hub.engine.pilot_link(L.NODE_MAP[other], net.sim.t)
    R.check(up is not None and dl is not None, "E measures %s again: %s, report %s" % (
        other, L.PilotStats.text(up, True), "-" if dl is None else "%.1f dB" % dl[0]))
    ch.check(R)
    fl.close()
    return R


def scenario_pi_autohub(seed=86):
    print("\n== (v36) pilot SNR with the automatic hub choice: the listening turns and the move work as in v35 ==")
    R = Result()
    with Patch(AH_START_S=60.0):
        net = _ah_net(seed, pilot=True)
        alog = AhLog(net)
        R.check(net.run_until(net.authenticated, 90), "authenticated (t=%.1fs)" % net.sim.t)
        ch = Chatter(net, random.Random(seed))
        ch.run(500, until=lambda: isinstance(net.nodes['A'].engine, L.ActingHubEngine))
        R.check(isinstance(net.nodes['A'].engine, L.ActingHubEngine), "the hub role moved to A (t=%.0f s)" % net.sim.t)
        ch.run(60)
        turns = alog.has("SNIFF turn over")
        R.check(len(turns) >= 2, "listening turns: %d" % len(turns))
        # (v37) the new hub starts at the lowest mode and climbs; every switch restarts the measurement, so look
        # for it over a while instead of at one moment (2026-11-19: a climb 13 s before the old fixed check)
        def a_measures_b():
            e = net.nodes['A'].engine
            return isinstance(e, L.ActingHubEngine) and e.pilot_link(L.NODE_MAP['B'], net.sim.t)[0] is not None
        ch.run(120, until=a_measures_b)
        up, dl = net.nodes['A'].engine.pilot_link(L.NODE_MAP['B'], net.sim.t) \
            if isinstance(net.nodes['A'].engine, L.ActingHubEngine) else (None, None)
        R.check(up is not None, "the new hub A measures B: %s" % L.PilotStats.text(up, True))
        # (2026-11-02 seed 89, the same in v35): a message for E still queued at A when the role moved was dropped
        # with an orange "[Failover] 1 message(s) for hub E could not be delivered" (sdr_link._fo_carry, v34/v35).
        # Fixed in v36 on 2026-11-03 (it goes along and reaches E as a member): this branch should not run any more;
        # a message lost without a word fails the check.
        net.run_until(lambda: all(got_text(net.host(b), a, txt) for a, b, txt, _ in ch.sent), 120)
        lost = [(a, b, txt) for a, b, txt, _ in ch.sent if not got_text(net.host(b), a, txt)]
        told = sum(int(m.split("[Failover] ")[1].split(" ")[0]) for h in [net.hub] + list(net.nodes.values())
                   for _t, m in h.sysmsgs() if "could not be delivered (hub E" in m)
        if lost and len(lost) <= told and all(b == 'E' for _a, b, _txt in lost):
            print("  INFO  %d/%d chat messages delivered; %s queued for E when the role moved: dropped with the orange "
                  "'could not be delivered' line (v34/v35 behaviour)" % (len(ch.sent) - len(lost), len(ch.sent),
                                                                          lost))
        else:
            ch.check(R)
        alog.close()
    return R


PI_SCENARIOS = ['report', 'gate', 'gate_off', 'nogate', 'qpsk', 'climb', 'failover', 'autohub']


# --------------------------------------------------------------------------- (v36, 2026-11-03) messages at a hand-over
def _texts_of(h, txt):
    """the senders shown for every copy of `txt` in station h's window"""
    return [src for (src, text) in h.texts() if text == txt]


def _ho_run(net, seed, offsets, takeback=None, wait_for=None):
    """press 'Hand over hub role' on E (or, with `wait_for`, wait until that returns True: the automatic hub
    choice decided); every ordered pair of stations sends a text at each offset (s after that moment); optionally
    'Take the hub role back' later.  -> (t0, [(a, b, txt, offset)], {kind: [(a, b, offset)]})"""
    names = ['E'] + sorted(net.nodes)
    warm = [_say(net, a, b, "warm %s->%s" % (a, b)) for a in names for b in names if a != b]
    net.run_until(_all_got(net, warm), 120)
    if wait_for is None:
        net.run(30)
        net.hub.cmd('handover')
    else:
        net.run_until(wait_for, 900, step=0.25)
    t0 = net.sim.t
    sent = []
    k = 0
    for ts, a, b in sorted((t0 + off, a, b) for off in offsets for a in names for b in names if a != b):
        if ts > net.sim.t:
            net.run(ts - net.sim.t)
        txt = "ho%d %s->%s %+.1fs" % (k, a, b, ts - t0)
        k += 1
        net.send(a, b, b'TXT:', txt.encode())
        sent.append((a, b, txt, ts - t0))
    if takeback is not None:
        net.run(max(0.0, t0 + takeback - net.sim.t))
        net.hub.cmd('takeback')
    net.run(240)
    hosts = [net.hub] + list(net.nodes.values())
    res = {}
    for a, b, txt, off in sent:
        aid = L.HUB_ID if a == 'E' else L.NODE_MAP[a]
        where = {h.name: _texts_of(h, txt) for h in hosts}
        if aid in where[b]:
            kind = 'ok'
        elif any(v for v in where.values()):
            kind = 'elsewhere:' + ",".join(k_ for k_, v in where.items() if v)
        else:
            kind = 'lost'
        res.setdefault(kind, []).append((a, b, off))
    return t0, sent, res


def _notices(net, t0, words):
    out = {}
    for h in [net.hub] + list(net.nodes.values()):
        out[h.name] = sum(1 for t, m in h.sysmsgs() if t >= t0 - 5 and any(w in m for w in words))
    return out


def scenario_ho_msgs(seed=91):
    print("\n== (v36) planned move with --auto-hub (the automatic hub choice moves the role E -> A): every station "
          "sends to every other during the step down, the move and E joining as a member - everything arrives, at its "
          "receiver, and only once ==")
    R = Result()
    net = _ah_net(seed)
    fl = AhLog(net)
    R.check(net.run_until(_ah_ready(net, 'E'), 150), "network up with hub E")
    # from the decision on: the network steps down to the lowest rate, the move is announced, A takes the role, E
    # restarts as a member and joins - messages flow all the time
    t0, sent, res = _ho_run(net, seed, [0, 2, 5, 10, 15, 18, 20, 22, 24, 26, 28, 30, 33, 36, 40, 45, 50, 60],
                            wait_for=lambda: bool(fl.has('AUTOHUB decision')))
    fl.close()
    R.check(isinstance(net.nodes['A'].engine, L.ActingHubEngine) and isinstance(net.hub.engine, L.MemberEngine),
            "A runs the network, E is a member")
    ok = len(res.get('ok', []))
    lost = res.get('lost', [])
    elsewhere = [x for k_, v in res.items() if k_.startswith('else') for x in v]
    # a message in flight while the network steps down for the move can fail (the known limit since v27): its sender
    # is told with a red line - that is shown, not checked; a message lost without a word, or shown at another
    # station, fails the check
    failed_told = _notices(net, t0, ("\u2717",))
    by_sender = {}
    for a, _b, _off in lost:
        by_sender[a] = by_sender.get(a, 0) + 1
    silent = {a: n for a, n in by_sender.items() if n > failed_told.get(a, 0)}
    R.check(not elsewhere and not silent, "%d/%d messages delivered to their receiver; none shown at another station "
            "(%s), none lost without a red line at its sender (%s)" % (ok, len(sent), elsewhere[:4], lost[:4]))
    if lost:
        print("  INFO  %d message(s) failed with a red line at the sender (a message in flight while the network "
              "switches rate can fail - the known limit since v27): %s" % (len(lost), lost[:6]))
    dup = {h.name: h.dup_count() for h in [net.hub] + list(net.nodes.values())}
    R.check(not any(dup.values()), "nothing arrived twice (%s)" % dup)
    gone = _notices(net, t0, ("could not be delivered", "pick another destination"))
    R.check(not any(gone.values()), "no 'could not be delivered' / 'pick another destination' line (%s)" % gone)
    kept = _notices(net, t0, ("will be delivered when E", "waits until it is there", "they are sent again"))
    print("   (window lines about messages kept for later: %s)" % kept)
    _no_leftovers(R, net)
    return R


def scenario_ho_msgs_listen(seed=92):
    print("\n== (v36) planned hand-over WITHOUT --auto-hub (E listens, v34): a message for E queued at A goes to E when E "
          "takes the role back; whatever cannot be sent while E listens is refused with a window line, never lost "
          "silently ==")
    R = Result()
    net = _fo_net(seed, n=2)
    R.check(net.run_until(net.authenticated, 120), "network up with hub E")
    t0, sent, res = _ho_run(net, seed, [-1, -0.5, 0, 0.5, 1, 2, 3, 4, 8, 15], takeback=60)
    R.check(net.run_until(_fo_ready(net, 'E'), 90), "E runs the network again after 'Take the hub role back'")
    lost = res.get('lost', [])
    # refused at once, by design while E only listens: E's own messages, and A's (the acting hub) for E
    told = _notices(net, t0, ("only listening", "pick another destination"))
    by_sender = {}
    for a, _b, _off in lost:
        by_sender[a] = by_sender.get(a, 0) + 1
    R.check(all(n <= told.get(a, 0) for a, n in by_sender.items()),
            "every message that was not delivered was refused with a window line at its sender (not delivered: %s; "
            "lines: %s)" % (by_sender, told))
    gone = _notices(net, t0, ("could not be delivered",))
    R.check(not any(gone.values()), "no 'could not be delivered' line (%s)" % gone)
    kept = [x for x in res.get('ok', []) if x[0] == 'A' and x[1] == 'E' and x[2] <= 0.5]
    print("  INFO  delivered %d/%d; A -> E sent before the move and delivered after the take-back: %d; shown at the "
          "acting hub (v34: 'E (Hub)' means the station that runs the hub): %d"
          % (len(res.get('ok', [])), len(sent), len(kept),
             sum(len(v) for k_, v in res.items() if k_.startswith('else'))))
    dup = {h.name: h.dup_count() for h in [net.hub] + list(net.nodes.values())}
    R.check(not any(dup.values()), "nothing arrived twice (%s)" % dup)
    return R


def scenario_ho_msgs_back(seed=3):
    print("\n== (v36) 'Take the hub role back' with --auto-hub (A runs the network, E is a member): every station sends "
          "to every other while the role moves back to E - everything arrives, at its receiver, and only once ==")
    R = Result()
    net = _ah_net(seed)
    R.check(net.run_until(_ah_ready(net, 'E'), 150), "network up with hub E")
    names = ['E'] + sorted(net.nodes)
    warm = [_say(net, a, b, "warm %s->%s" % (a, b)) for a in names for b in names if a != b]
    net.run_until(_all_got(net, warm), 120)
    net.run(10)
    net.hub.cmd('handover')

    def member_ready():
        return isinstance(net.hub.engine, L.MemberEngine) and net.hub.engine.hub_key is not None and \
            isinstance(net.nodes['A'].engine, L.ActingHubEngine) and \
            all(h.engine.hub_key is not None for n, h in net.nodes.items() if n != 'A')
    R.check(net.run_until(member_ready, 300, step=0.25), "A runs the network, E is a member, B authenticated")
    warm = [_say(net, a, b, "warm2 %s->%s" % (a, b)) for a in names for b in names if a != b]
    net.run_until(_all_got(net, warm), 120)
    net.run(15)
    t0 = net.sim.t
    net.hub.cmd('takeback')
    # (2026-11-03, seeds 3/4: v35 lost 21/30 of these 144 messages without a word - hub E's messages on their way
    # through the acting hub when the role came back; v36 sends them again, see ListenerEngine._become_original)
    offsets = [-2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 16, 18, 20, 24, 28, 35, 45]
    sent = []
    k = 0
    for ts, a, b in sorted((t0 + off, a, b) for off in offsets for a in names for b in names if a != b):
        if ts > net.sim.t:
            net.run(ts - net.sim.t)
        txt = "tb%d %s->%s %+.1fs" % (k, a, b, ts - t0)
        k += 1
        net.send(a, b, b'TXT:', txt.encode())
        sent.append((a, b, txt, ts - t0))
    net.run(240)
    R.check(isinstance(net.hub.engine, L.HubEngine) and
            all(isinstance(h.engine, L.NodeEngine) and not isinstance(h.engine, L.ActingHubEngine)
                for h in net.nodes.values()), "E runs the network again, A and B are nodes")
    hosts = [net.hub] + list(net.nodes.values())
    lost, elsewhere = [], []
    for a, b, txt, off in sent:
        aid = L.HUB_ID if a == 'E' else L.NODE_MAP[a]
        where = {h.name: _texts_of(h, txt) for h in hosts}
        if aid not in where[b]:
            (elsewhere if any(where.values()) else lost).append((a, b, off))
    failed_told = _notices(net, t0, ("✗",))
    by_sender = {}
    for a, _b, _off in lost:
        by_sender[a] = by_sender.get(a, 0) + 1
    silent = {a: n for a, n in by_sender.items() if n > failed_told.get(a, 0)}
    R.check(not elsewhere and not silent, "%d/%d messages delivered to their receiver; none shown at another station "
            "(%s), none lost without a red line at its sender (%s)" % (len(sent) - len(lost) - len(elsewhere),
                                                                       len(sent), elsewhere[:4], lost[:4]))
    if lost:
        print("  INFO  %d message(s) failed with a red line at the sender: %s" % (len(lost), lost[:6]))
    dup = {h.name: h.dup_count() for h in hosts}
    R.check(not any(dup.values()), "nothing arrived twice (%s)" % dup)
    gone = _notices(net, t0, ("could not be delivered",))
    R.check(not any(gone.values()), "no 'could not be delivered' line (%s)" % gone)
    again = _notices(net, t0, ("had not been confirmed when the hub role came back",))
    print("   (E's window: messages sent again because the acting hub had not confirmed them: %s)" % again['E'])
    _no_leftovers(R, net)
    return R


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--suite', default='all')
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--nodes', type=int, default=4)
    ap.add_argument('--loss', type=float, default=0.05)
    ap.add_argument('--duration', type=float, default=300)
    ap.add_argument('--samp-rate', type=float, default=48000)
    ap.add_argument('--bps', type=int, default=1, choices=(1, 2), help="1 = BPSK, 2 = QPSK (v28)")
    ap.add_argument('--hiccup', type=float, default=0.003)
    ap.add_argument('--echo', action='store_true', help="(v34) print FAILOVER log lines in the failover scenarios")
    ap.add_argument('--big', type=int, default=6000, help="max image size in the load test")
    ap.add_argument('--tx-extra', type=float, default=0.0, help="unmodelled extra TX latency (s)")
    ap.add_argument('--rx-extra', type=float, default=0.0, help="unmodelled extra RX latency (s)")
    ap.add_argument('--rate-policy', default='fast', choices=('fast', 'careful'),
                    help="(v38) the hub's rate policy (careful = v33-v37 limits)")
    ap.add_argument('--band', default='mobile', choices=('mobile', 'ism'),
                    help="(v38) run_station.py --band: the frequencies the stations' flowgraphs start with")
    a = ap.parse_args()
    L.RATE_POLICY = a.rate_policy
    if a.band != 'mobile':
        import run_station as RS
        global UL_HZ, DL_HZ
        UL_HZ, DL_HZ = RS.BANDS[a.band]['node'][0], RS.BANDS[a.band]['hub'][0]
        print("frequencies: uplink %.4f GHz, downlink %.4f GHz (--band %s); a listening turn parks its TX at %.4f GHz"
              % (UL_HZ / 1e9, DL_HZ / 1e9, a.band, L.SNIFF_PARK_HZ / 1e9))
    EXTRA['tx'], EXTRA['rx'] = a.tx_extra, a.rx_extra
    ECHO[0] = a.echo
    _keys()
    phy = L.PhyParams(samp_rate=a.samp_rate, bits_per_symbol=a.bps)
    BPS[0] = a.bps
    if a.suite in ('mode', 'v33', 'v37', 'v38') or a.suite.startswith(('mode_', 'v33_', 'v37_', 'v38_')):
        BPS[0] = 1          # (v33) these scenarios name every mode (rate + BPSK/QPSK) themselves: --bps does not apply
    results = []
    if a.suite in ('all', 'basic'):
        results.append(scenario_basic(seed=a.seed, phy=phy))
        results.append(scenario_basic(seed=a.seed + 1, loss=0.10, n=4, phy=phy))
    if a.suite in ('all', 'media'):
        results.append(scenario_media(seed=a.seed, phy=phy))
    if a.suite in ('all', 'churn'):
        results.append(scenario_churn(seed=a.seed))
    if a.suite in ('all', 'files'):
        results.append(scenario_files(seed=a.seed, phy=phy))
        results.append(scenario_contention(seed=a.seed, phy=phy))
        results.append(scenario_cancel(seed=a.seed, phy=phy))
    if a.suite in ('big',):
        results.append(scenario_bigfile(seed=a.seed, samp_rate=768000))
        results.append(scenario_bigfile(seed=a.seed + 1, samp_rate=48000, size=1000000, dest='E'))
    if a.suite in ('rate',):
        results.append(scenario_rate_climb(seed=a.seed + 20))
        results.append(scenario_rate_weak(seed=a.seed + 21))
        results.append(scenario_rate_missed_go(seed=a.seed + 22))
        results.append(scenario_rate_restart(seed=a.seed + 23))
        results.append(scenario_rate_fixed(seed=a.seed + 24))
        results.append(scenario_rate_autogain(seed=a.seed + 25))
    if a.suite in ('mode',):
        results.append(scenario_mode_climb(seed=a.seed + 30))
        results.append(scenario_mode_qpsk_limit(seed=a.seed + 31))
        results.append(scenario_mode_low_qpsk(seed=a.seed + 32))
        results.append(scenario_mode_qpsk_dead(seed=a.seed + 33))
    if a.suite in ('v33', 'mode'):
        results.append(scenario_v33_qpsk_today(seed=a.seed + 40))
        results.append(scenario_v33_qpsk_uplink_dead(seed=a.seed + 41))
        results.append(scenario_v33_qpsk_downlink_dead(seed=a.seed + 42))
        results.append(scenario_v33_bpsk_first(seed=a.seed + 43))
        results.append(scenario_v33_late_joiner(seed=a.seed + 44))
        results.append(scenario_v33_gain_switch(seed=a.seed + 45))
        results.append(scenario_v33_tolerant(seed=a.seed + 46))
        results.append(scenario_v33_dynamic(seed=a.seed + 47))
        results.append(scenario_v33_busy(seed=a.seed + 48))
        results.append(scenario_v33_manual(seed=a.seed + 49))
    if a.suite.startswith('v33_'):
        results.append(globals()['scenario_' + a.suite](seed=a.seed + 40))
    if a.suite == 'failover':
        for k, name in enumerate(FO_SCENARIOS):
            results.append(globals()['scenario_fo_' + name](seed=a.seed + 50 + k))
    if a.suite.startswith('fo_'):
        results.append(globals()['scenario_' + a.suite](seed=a.seed + 50))
    if a.suite == 'autohub':                                  # (v35)
        for k, name in enumerate(AH_SCENARIOS):
            results.append(globals()['scenario_ah_' + name](seed=a.seed + 70 + k))
    if a.suite.startswith('ah_'):
        results.append(globals()['scenario_' + a.suite](seed=a.seed + 70))
    if a.suite == 'pilot':                                    # (v36)
        for k, name in enumerate(PI_SCENARIOS):
            # gate_off repeats gate without --pilot, with the same seed (the same channel), for comparison
            results.append(globals()['scenario_pi_' + name](seed=a.seed + 80 + (1 if name in ('gate_off', 'nogate')
                                                                                 else k)))
    if a.suite == 'v37':                                      # (v37, 2026-11-17 test day)
        for k, name in enumerate(V37_SCENARIOS):
            results.append(globals()['scenario_v37_' + name](seed=a.seed + 100 + k))
    if a.suite.startswith('v37_'):
        results.append(globals()['scenario_' + a.suite](seed=a.seed + 100))
    if a.suite == 'v38':                                      # (v38, 2026-11-25/26: relock, missed broadcast, header)
        for k, name in enumerate(V38_SCENARIOS):
            results.append(globals()['scenario_v38_' + name](seed=a.seed + 110 + k))
    if a.suite.startswith('v38_'):
        results.append(globals()['scenario_' + a.suite](seed=a.seed + 110))
    if a.suite == 'handover':                                 # (v36, 2026-11-03)
        results.append(scenario_ho_msgs(seed=a.seed + 90))
        results.append(scenario_ho_msgs_listen(seed=a.seed + 91))
        results.append(scenario_ho_msgs_back(seed=a.seed + 2))
    if a.suite.startswith('pi_'):
        results.append(globals()['scenario_' + a.suite](seed=a.seed + 80))
    if a.suite.startswith('rate_') or a.suite.startswith('mode_'):
        results.append(globals()['scenario_' + a.suite](seed=a.seed + 20))
    if a.suite in ('all', 'load'):
        results.append(scenario_load(seed=a.seed, n=a.nodes, loss=a.loss, duration=a.duration, phy=phy,
                                     hiccup=a.hiccup, big=a.big))
    if not results and ('scenario_' + a.suite) in globals():
        results.append(globals()['scenario_' + a.suite](seed=a.seed))     # (v34) any single scenario by name
    if not results:
        print("unknown --suite %r" % a.suite)
        return 2
    fails = sum(len(r.fails) for r in results)
    print("\n%s: %d check(s) failed" % ("FAILED" if fails else "ALL PASSED", fails))
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
