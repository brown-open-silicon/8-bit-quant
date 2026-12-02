"""Reset-tree exposure: the cells that drive asynchronous RESET_B/SET_B pins in a gate-level netlist.

  python3 scripts/rsttree.py runs/<tag>/final/nl/npu_top.nl.v $PDK_ROOT/sky130A/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib
"""
# Reset-tree exposure in a gate-level netlist: which cells drive async RESET_B/SET_B pins.
import re, sys, glob, os, collections
nl, lib = sys.argv[1], sys.argv[2]
area = {}
cur = None
for line in open(lib):
    m = re.match(r'\s*cell\s*\(\s*"?([\w]+)"?\s*\)', line)
    if m: cur = m.group(1); continue
    m = re.match(r'\s*area\s*:\s*([\d.]+)', line)
    if m and cur and cur not in area: area[cur] = float(m.group(1))
txt = open(nl).read()
inst_re = re.compile(r'^\s*(sky130_\w+)\s+(\S+)\s*\((.*?)\);', re.S | re.M)
pin_re = re.compile(r'\.(\w+)\s*\(\s*([^()]*?)\s*\)')
OUT = {"X", "Y", "Q", "Q_N"}
drv = {}; cells = {}
nflop = 0; nasync = 0; loads = collections.Counter()
for m in inst_re.finditer(txt):
    typ, name, body = m.group(1), m.group(2), m.group(3)
    pins = dict(pin_re.findall(body))
    cells[name] = (typ, pins)
    for p, n in pins.items():
        if p in OUT: drv[n] = name
    if "__df" in typ or "__edf" in typ or "__sdf" in typ:
        nflop += 1
        for p in ("RESET_B", "SET_B"):
            if p in pins and pins[p] not in ("1'b1", "1'h1"):
                nasync += 1; loads[pins[p]] += 1
BUF = re.compile(r"__(buf|clkbuf|inv|clkinv|dlygate|clkdlybuf|dlymetal)")
seen = set(); cone = collections.Counter(); cone_area = 0.0; stop = collections.Counter()
stack = list(loads)
while stack:
    n = stack.pop()
    d = drv.get(n)
    if d is None or d in seen: continue
    seen.add(d)
    typ, pins = cells[d]
    if "__df" in typ:            # reached a synchronizer flop
        stop[typ] += 1; continue
    cone[typ] += 1; cone_area += area.get(typ, 0)
    for p, nn in pins.items():
        if p not in OUT and p not in ("VPWR", "VGND", "VPB", "VNB"): stack.append(nn)
tot_area = sum(area.get(t, 0) for t, _ in cells.values())
flop_area = sum(area.get(t, 0) for t, _ in cells.values() if "__df" in t)
print(f"cells {len(cells)}  flops {nflop}  async-reset flops {nasync} ({100*nasync/max(nflop,1):.1f}%)")
print(f"reset nets {len(loads)}  max fanout per net {max(loads.values())}")
print(f"cells in the combinational reset cone: {sum(cone.values())}, area {cone_area:.0f} um^2 "
      f"({100*cone_area/flop_area:.2f}% of flop area {flop_area:.0f} um^2)")
print("cone by type:", ", ".join(f"{t.split('__')[1]}:{c}" for t, c in cone.most_common(12)))
print("cone ends at flops:", dict(stop))
