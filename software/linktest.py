"""
linktest.py - radio link test for the flowgraphs, WITHOUT the network protocol.

Checks the physical link hub <-> one node: frame loss in each direction, where in a burst
frames are lost (start of burst = receiver lock-in too slow), and the round-trip latency
that the polling protocol has to allow for.

  Hub PC  (hub flowgraph running):   python linktest.py --role hub --node A
  Node PC (node flowgraph running):  python linktest.py --role node --node A

Every --period seconds the hub sends a burst of --probes numbered frames to the node;
the node answers at once with --replies numbered frames.  The hub prints one line per burst
and a summary on Ctrl+C.  Use the same --lead on both sides (filler frames before a burst).
Run it with the original and the new symbol-sync block to compare them.
"""

import argparse
import collections
import math
import struct
import sys
import threading
import time

import sdr_link as L

TEST_TOTAL = 0xFFFD          # marks link-test frames (ignored by the chat apps)
PROBE, REPLY = 1, 2


def frame(magic, burst, kind, idx, n, dest, src, extra=b""):
    data = struct.pack(">BHH", kind, idx, n) + extra
    return L.pack_frame(magic, burst, idx, TEST_TOTAL, len(data), dest, src, data)


def parse(raw):
    magic, burst, idx, total, plen, dest, src, data = L.unpack_frame(raw)
    if total != TEST_TOTAL:
        return None
    kind, idx2, n = struct.unpack(">BHH", data[:5])
    return dict(burst=burst, kind=kind, idx=idx2, n=n, dest=dest, src=src, extra=data[5:plen])


class Radio:
    def __init__(self, zmq, tx, rx, want_magic, phy):
        self.zmq = zmq
        self.phy = phy
        ctx = zmq.Context()
        self.tx = ctx.socket(zmq.PUSH)
        self.tx.setsockopt(zmq.LINGER, 0)
        self.tx.connect(tx)
        self.rx = ctx.socket(zmq.SUB)
        self.rx.setsockopt(zmq.RCVHWM, 0)
        self.rx.connect(rx)
        self.rx.setsockopt(zmq.SUBSCRIBE, b"")
        self.parser = L.FrameParser(want_magic)
        self.poller = zmq.Poller()
        self.poller.register(self.rx, zmq.POLLIN)

    def send_burst(self, frames):
        # (v38 protocol 8) in radio packets: at the QPSK modes up to four chunks share one (L.pack_burst); the
        # lead-in lasts as long as phy.lead 60-byte fillers
        ph = self.phy
        n_lead = int(math.ceil(ph.lead * ph.t_frame / ph.t_unit - 1e-9))
        body, n_body = L.pack_burst(frames, ph.pkt_len)
        data = ph.filler_packet * n_lead + body + ph.filler_packet * ph.trail
        step = max(1, 1800 // ph.pkt_len) * ph.pkt_len
        for i in range(0, len(data), step):
            self.tx.send(data[i:i + step])
        return (n_lead + n_body + ph.trail) * ph.t_unit       # air time of the whole burst

    def recv(self, timeout_s):
        """Return list of (time, parsed) received within timeout."""
        out = []
        if dict(self.poller.poll(int(timeout_s * 1000))):
            while True:
                try:
                    msg = self.rx.recv(self.zmq.NOBLOCK)
                except self.zmq.Again:
                    break
                t = time.perf_counter()
                for raw in self.parser.feed(msg):
                    p = parse(raw)
                    if p:
                        out.append((t, p))
        return out


def run_node(radio, me, n_replies, stop):
    print("Node %s: waiting for the hub's test bursts (Ctrl+C to stop)..." % L.node_name(me), flush=True)
    seen = collections.OrderedDict()      # burst -> [count, first_time]
    answered = set()
    while not stop.is_set():
        for t, p in radio.recv(0.02):
            if p['kind'] != PROBE or p['dest'] != me:
                continue
            st = seen.setdefault(p['burst'], [0, t, p['n']])
            st[0] += 1
            if p['idx'] == p['n'] - 1:                   # last probe: answer immediately
                _answer(radio, me, p['burst'], st, n_replies, answered)
        now = time.perf_counter()
        for b, st in list(seen.items()):                 # last probe lost: answer after a short wait
            if b not in answered and now - st[1] > (st[2] + 2) * radio.phy.t_frame + 0.4:
                _answer(radio, me, b, st, n_replies, answered)
        while len(seen) > 50:
            seen.popitem(last=False)


def _answer(radio, me, burst, st, n_replies, answered):
    if burst in answered:
        return
    answered.add(burst)
    extra = struct.pack(">HH", st[0], st[2])
    radio.send_burst([frame(L.MAGIC_NODE, burst, REPLY, i, n_replies, L.HUB_ID, me, extra) for i in range(n_replies)])
    print("  burst %4d: received %2d/%d probes, replied" % (burst, st[0], st[2]), flush=True)


def run_hub(radio, node, n_probes, n_replies, period, stop):
    phy = radio.phy
    print("Hub: testing link to node %s - %d probes down, %d replies up, every %.1f s, lead %d, %s"
          % (L.node_name(node), n_probes, n_replies, period, phy.lead, phy.describe()), flush=True)
    print(" burst | down (node got) | up (hub got) | lost reply positions | round trip | excess latency")
    tot = dict(bursts=0, down=0, down_n=0, up=0, up_n=0, answered=0)
    pos_lost = collections.Counter()
    excess_all = []
    burst = 0
    try:
        _hub_loop(radio, node, n_probes, n_replies, period, stop, tot, pos_lost, excess_all)
    except KeyboardInterrupt:
        pass
    _summary(phy, tot, pos_lost, excess_all, n_probes, n_replies)


def _hub_loop(radio, node, n_probes, n_replies, period, stop, tot, pos_lost, excess_all):
    phy = radio.phy
    burst = 0
    while not stop.is_set():
        burst += 1
        t0 = time.perf_counter()
        radio.send_burst([frame(L.MAGIC_HUB, burst, PROBE, i, n_probes, node, L.HUB_ID) for i in range(n_probes)])
        got = {}
        down = None
        first = None
        while time.perf_counter() - t0 < period and not stop.is_set():
            for t, p in radio.recv(0.02):
                if p['kind'] == REPLY and p['burst'] == burst and p['src'] == node:
                    got.setdefault(p['idx'], t)
                    down = struct.unpack(">HH", p['extra'][:4])
                    first = t if first is None else min(first, t)
        if stop.is_set() and not got:
            break                                        # interrupted while waiting: don't count this burst
        tot['bursts'] += 1
        tot['up_n'] += n_replies
        tot['down_n'] += n_probes
        if not got:
            print(" %5d | ?               |  0/%-2d        | all (no answer)      |     -      |" % (burst, n_replies),
                  flush=True)
            continue
        tot['answered'] += 1
        tot['up'] += len(got)
        tot['down'] += down[0]
        lost = [i for i in range(n_replies) if i not in got]
        pos_lost.update(lost)
        # round trip to the first reply frame we got, minus pure air time of what had to go over the air first
        i0 = min(got)
        rtt = got[i0] - t0
        air = (phy.lead + n_probes + phy.lead + i0 + 1) * phy.t_frame
        excess = rtt - air
        excess_all.append(excess)
        print(" %5d |  %2d/%-2d          |  %2d/%-2d        | %-20s | %6.3f s   | %6.3f s"
              % (burst, down[0], down[1], len(got), n_replies, (",".join(map(str, lost)) or "-")[:20], rtt, excess),
              flush=True)


def _summary(phy, tot, pos_lost, excess_all, n_probes, n_replies):
    print("\n===== summary over %d bursts =====" % tot['bursts'])
    if tot['answered'] == 0:
        print("The node never answered. Either it does not hear the hub (run linktest on the node and see if it "
              "prints anything) or the hub does not hear the node, or the two run different --samp-rate.")
        print("RESULT rate %s | answered 0/%d | no link" % (phy.rate_text(), tot['bursts']), flush=True)
        return
    print("node answered        : %d of %d bursts" % (tot['answered'], tot['bursts']))
    down_loss = 100 - 100.0 * tot['down'] / max(1, tot['answered'] * n_probes)
    up_loss = 100 - 100.0 * tot['up'] / max(1, tot['answered'] * n_replies)
    print("RESULT rate %s | answered %d/%d | downlink loss %.1f %% | uplink loss %.1f %% | %d probes / %d replies per burst"
          % (phy.rate_text(), tot['answered'], tot['bursts'], down_loss, up_loss, n_probes, n_replies), flush=True)
    print("downlink frame loss  : %.1f %%  (hub -> node, in answered bursts)" % (100 - 100.0 * tot['down'] / max(1, tot['answered'] * n_probes)))
    print("uplink frame loss    : %.1f %%  (node -> hub, in answered bursts)" % (100 - 100.0 * tot['up'] / max(1, tot['answered'] * n_replies)))
    print("uplink loss by position in the reply burst (0 = first frame after the %d fillers):" % phy.lead)
    print("   " + "  ".join("%d:%d%%" % (i, round(100.0 * pos_lost[i] / tot['answered'])) for i in range(n_replies)))
    if excess_all:
        excess_all.sort()
        mx = excess_all[-1]
        budget = 2 * phy.rx_lat_max + 2 * phy.tx_start_max + phy.react_max
        print("excess latency       : median %.3f s, max %.3f s  (the apps allow %.3f s)"
              % (excess_all[len(excess_all) // 2], mx, budget))
        if mx > budget:
            print("  -> start hub.py and the nodes with  --slack %.1f" % (int((mx - budget + 0.25) * 10) / 10.0 + 0.1))
        else:
            print("  -> latency is within what the apps allow; --slack is not needed")
    n_ans = float(tot['answered'])
    first_rate = sum(pos_lost[i] for i in range(min(3, n_replies))) / (3 * n_ans)
    rest = [pos_lost[i] / n_ans for i in range(3, n_replies)]
    rest_rate = sum(rest) / len(rest) if rest else 0.0
    if rest and first_rate >= 0.10 and first_rate > 2 * rest_rate:
        print("  -> losses concentrate at the START of bursts: the hub receiver locks in too slowly."
              " Try --lead 5 here and in the apps, and/or the original symbol-sync block.")


def main():
    ap = L.add_link_args(argparse.ArgumentParser(description=__doc__,
                                                 formatter_class=argparse.RawDescriptionHelpFormatter))
    ap.add_argument('--role', choices=['hub', 'node'], required=True)
    ap.add_argument('--node', choices=L.PERIPHERAL_NAMES, default='A')
    ap.add_argument('--probes', type=int, default=0, help="frames per hub burst (0 = about 0.5 s of air time: 10 at "
                                                          "48 kS/s ... 160 at 768 kS/s)")
    ap.add_argument('--replies', type=int, default=0, help="frames per node reply burst (0 = like --probes)")
    ap.add_argument('--period', type=float, default=2.0, help="seconds between hub bursts")
    ap.add_argument('--count', type=int, default=0, help="stop after this many bursts (hub; 0 = until Ctrl+C)")
    a = ap.parse_args()
    phy = L.phy_from_args(a)
    auto = int(min(160, max(10, round(0.48 / phy.t_frame))))       # same on both sides for the same rate
    a.probes = a.probes or auto
    a.replies = a.replies or auto
    import zmq
    me = L.NODE_MAP[a.node]
    stop = threading.Event()
    if a.role == 'hub':
        radio = Radio(zmq, a.tx, a.rx, L.MAGIC_NODE, phy)
        if a.count:
            threading.Timer(a.count * a.period + 0.5, stop.set).start()
        run_hub(radio, me, a.probes, a.replies, a.period, stop)
    else:
        radio = Radio(zmq, a.tx, a.rx, L.MAGIC_HUB, phy)
        try:
            run_node(radio, me, a.replies, stop)
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
