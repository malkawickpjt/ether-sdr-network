"""
file_whatsappRING3.py - peripheral node (A, B, C or D) of the star network (PyQt5 UI).

All radio/protocol work runs in sdr_link.NodeEngine on its own thread; the window is chat_ui.ChatWindow
(shared with the hub).  Start it with run_station.py (recommended), or run the flowgraph first
(tranceiver.py with the peripheral frequencies) and then:

    python file_whatsappRING3.py            # asks which node this is
    python file_whatsappRING3.py --node B   # no dialog
"""

import argparse
import sys

from PyQt5.QtWidgets import QApplication, QInputDialog

import sdr_link as L
from chat_ui import ChatWindow, LinkSignals, encode_image   # noqa: F401  (kept for older scripts)


class PeripheralNode(ChatWindow):
    def __init__(self, my_id_str, args):
        self.my_id_str = my_id_str
        self.my_id_int = L.NODE_MAP[my_id_str]
        super().__init__("Ether — Node %s" % my_id_str,
                         [n for n in L.PERIPHERAL_NAMES if n != my_id_str] + ["E (Hub)", "Broadcast"], args, 600)
        self.status_label.setText("Waiting for the hub...")

    def make_engine(self, phy):
        return L.make_engine(self.my_id_str, phy, emit=self._emit, fo=L.failover_from_args(self.args, self.my_id_str))

    def start_text(self, phy):
        return ("<i>[System] Node %s started. PHY: %s. Waiting for the hub's poll...</i>"
                % (self.my_id_str, phy.describe()))


def main():
    parser = L.add_link_args(argparse.ArgumentParser(description="SDR star network - peripheral node"))
    parser.add_argument('--node', choices=L.PERIPHERAL_NAMES, help="which node this is (skips the dialog)")
    args, qt_args = parser.parse_known_args()
    app = QApplication([sys.argv[0]] + qt_args)
    node_id = args.node
    if not node_id:
        node_id, ok = QInputDialog.getItem(None, "Select Node ID", "Which node is this?", L.PERIPHERAL_NAMES, 0, False)
        if not ok or not node_id:
            return
    window = PeripheralNode(node_id, args)
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
