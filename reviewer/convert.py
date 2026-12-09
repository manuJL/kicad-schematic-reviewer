"""Convert KiCad netlists into the compact COMPONENTS/NETS text the model was trained on.

Supported inputs:
  * KiCad XML netlist  (kicad-cli sch export netlist --format kicadxml, or the %I file
    that the Schematic Editor passes to BOM scripts)
  * The compact text format itself (COMPONENTS: ... NETS: ...)

Only the Python standard library is used, so this runs inside KiCad's bundled Python.
"""
import re
import xml.etree.ElementTree as ET

# Single-pin nets that KiCad names "unconnected-(U1-RESET-Pad29)" are dropped to save
# tokens, unless they belong to a critical pin the "floating" rule cares about.
KEEP_UNCONNECTED = re.compile(r"RESET|RST|\bEN\b|BOOT", re.I)


def parse_kicad_xml(path):
    """Return (comps, nets): comps = [(ref, value, footprint)], nets = [(name, ["REF.PIN", ...])]."""
    root = ET.parse(path).getroot()
    comps = []
    for c in root.iter("comp"):
        value = (c.findtext("value") or "").strip().replace(" ", "_")
        footprint = (c.findtext("footprint") or "").strip()
        comps.append((c.get("ref"), value, footprint))
    nets = []
    nets_el = root.find("nets")
    for n in (nets_el.iter("net") if nets_el is not None else []):
        name = n.get("name") or ""
        nodes = [f'{x.get("ref")}.{x.get("pin")}' for x in n.iter("node")]
        if name.startswith("unconnected-") and not KEEP_UNCONNECTED.search(name):
            continue
        nets.append((name, nodes))
    return comps, nets


def parse_text(text):
    """Parse the compact COMPONENTS/NETS text back into (comps, nets)."""
    comps, nets, section = [], [], None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line == "COMPONENTS:":
            section = "c"
            continue
        if line == "NETS:":
            section = "n"
            continue
        if section == "c":
            m = re.match(r"(\S+)\s+(.*?)\s+fp=(\S*)$", line)
            if m:
                ref, value, fp = m.groups()
                comps.append((ref, value, "" if fp == "<none>" else fp))
        elif section == "n":
            name, _, rest = line.rpartition(": ") if ": " in line else (line.rstrip(":"), "", "")
            nets.append((name, rest.split()))
    return comps, nets


def to_text(comps, nets):
    """Render (comps, nets) in the exact training format."""
    t = "COMPONENTS:\n" + "\n".join(f"{r} {v} fp={fp or '<none>'}" for r, v, fp in comps)
    return t + "\nNETS:\n" + "\n".join(f"{n}: {' '.join(p)}" for n, p in nets)


def load(path):
    """Load a .xml / .net (XML) netlist or a compact .txt netlist."""
    with open(path, encoding="utf-8", errors="replace") as f:
        head = f.read(200).lstrip()
    if head.startswith("<"):
        return parse_kicad_xml(path)
    with open(path, encoding="utf-8") as f:
        return parse_text(f.read())
