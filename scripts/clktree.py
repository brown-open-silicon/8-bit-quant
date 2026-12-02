"""Clock-tree exposure: the cells that drive flop CLK pins in a gate-level netlist (same arguments as rsttree.py)."""
import re, sys, collections
nl, lib = sys.argv[1], sys.argv[2]
area, cur = {}, None
for line in open(lib):
    m = re.match(r'\s*cell\s*\(\s*"?([\w]+)"?\s*\)', line)
    if m: cur = m.group(1); continue
    m = re.match(r'\s*area\s*:\s*([\d.]+)', line)
    if m and cur and cur not in area: area[cur] = float(m.group(1))
txt = open(nl).read()
inst_re = re.compile(r'^\s*(sky130_\w+)\s+(\S+)\s*\((.*?)\);', re.S | re.M)
pin_re = re.compile(r'\.(\w+)\s*\(\s*([^()]*?)\s*\)')
OUT = {"X", "Y", "Q", "Q_N", "GCLK"}
drv, cells, clkload = {}, {}, collections.Counter()
for m in inst_re.finditer(txt):
    typ, name, pins = m.group(1), m.group(2), dict(pin_re.findall(m.group(3)))
    cells[name] = (typ, pins)
    for p, n in pins.items():
        if p in OUT: drv[n] = name
    if "CLK" in pins and ("__df" in typ or "__edf" in typ): clkload[pins["CLK"]] += 1
seen, cone, a = set(), collections.Counter(), 0.0
leaf_fanout = collections.Counter()
stack = list(clkload)
while stack:
    n = stack.pop(); d = drv.get(n)
    if d is None or d in seen: continue
    seen.add(d); typ, pins = cells[d]
    cone[typ] += 1; a += area.get(typ, 0)
    for p, nn in pins.items():
        if p not in OUT and p not in ("VPWR", "VGND", "VPB", "VNB"): stack.append(nn)
flop_area = sum(area.get(t, 0) for t, _ in cells.values() if "__df" in t or "__edf" in t)
f = sorted(clkload.values())
print(f"clocked flops {sum(f)} on {len(f)} clock nets; flops per leaf net median {f[len(f)//2]}, max {f[-1]}")
print(f"clock-tree cells {sum(cone.values())}, area {a:.0f} um^2 ({100*a/flop_area:.2f}% of flop area {flop_area:.0f})")
print("by type:", ", ".join(f"{t.split('__')[1]}:{c}" for t, c in cone.most_common(10)))
