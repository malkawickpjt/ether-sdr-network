import sys, importlib, random
import sdr_link as L
names = sys.argv[1].split(',') if len(sys.argv) > 1 else ['A','B','C','D']
L.PERIPHERAL_NAMES[:] = names
L.PERIPHERALS[:] = list(range(1, len(names)+1))
L.NODE_MAP.clear(); L.NODE_MAP['Broadcast'] = 0
L.NODE_MAP.update({n: i+1 for i, n in enumerate(names)}); L.NODE_MAP['E (Hub)'] = L.HUB_ID
L.REV_NODE_MAP.clear(); L.REV_NODE_MAP.update({v: k for k, v in L.NODE_MAP.items()})
import netsim as N
N._keys(12)
sr = float(sys.argv[2]) if len(sys.argv) > 2 else 48000
dur = float(sys.argv[3]) if len(sys.argv) > 3 else 600
phy = L.PhyParams(samp_rate=sr)
r = N.scenario_load(seed=22, loss=0.05, n=len(names), duration=dur, phy=phy, hiccup=0.003, big=8000)
print("FAILS:", r.fails)
