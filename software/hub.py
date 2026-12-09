"""
hub.py - Node E, master hub of the star network (PyQt5 UI).

All radio/protocol work runs in sdr_link.HubEngine on its own thread; the window is chat_ui.ChatWindow
(shared with the nodes).  Start it with run_station.py (recommended), or run the flowgraph first
(tranceiver.py with the hub frequencies) and then:

    python hub.py                    # defaults: ZMQ 5555/5556, 48 kS/s, sps 4, BPSK
    python hub.py --samp-rate 96000  # if you change samp_rate in the flowgraph
"""

import argparse
import os
import sys

from PyQt5.QtWidgets import QApplication

import sdr_link as L
from chat_ui import ChatWindow, LinkSignals, encode_image   # noqa: F401  (kept for older scripts)


class HubParticipant(ChatWindow):
    def __init__(self, args):
        super().__init__("Ether — Hub E", ["Broadcast"] + L.PERIPHERAL_NAMES, args, 650)

    def make_engine(self, phy):
        if os.environ.get('SDR_RX_GAIN_FIXED') == '1' and L.SETTLE_MAX > 0:
            # (v37, 2026-11-20) the hub's RX gain is fixed (run_station.py --rx-gain-mode manual): there is no
            # automatic gain that needs time to recover after a strong node, so the "settle" pause before polling
            # a node after another one only wastes uplink time. On 2026-11-20 it had grown to 2.5-3 s per node
            # and left the uplink idle about half of the time (node uploads at 25-45 % of the mode's rate).
            L.SETTLE_MAX = 0.0
            L.log.info("SETTLE off: the hub's RX gain is fixed (--rx-gain-mode manual), no quiet time between "
                       "the nodes' turns")
        # (v34) with --failover the hub first listens (L.make_engine returns a ListenerEngine then)
        e = L.make_engine('E', phy, emit=self._emit, fo=L.failover_from_args(self.args, 'E'),
                          start_role=getattr(self.args, 'start_role', None))
        if hasattr(e, 'expected'):
            e.expected = L.nodes_from_args(self.args)       # (v37) --nodes A,B
        return e

    def start_text(self, phy):
        exp = L.nodes_from_args(self.args)
        if exp:
            who = "nodes %s (others only now and then)" % ", ".join(sorted(L.node_name(n) for n in exp))
        else:
            who = "nodes %s" % ", ".join(L.PERIPHERAL_NAMES)
        return "<i>[System] Hub started. PHY: %s. Polling %s.</i>" % (phy.describe(), who)


def main():
    parser = L.add_link_args(argparse.ArgumentParser(description="SDR star network - hub (node E)"))
    args, qt_args = parser.parse_known_args()
    app = QApplication([sys.argv[0]] + qt_args)
    window = HubParticipant(args)
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
