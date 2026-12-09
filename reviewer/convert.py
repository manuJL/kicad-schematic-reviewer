"""Convert KiCad netlists into the compact COMPONENTS/NETS text the model was trained on.

Supported inputs:
  * KiCad XML netlist  (kicad-cli sch export netlist --format kicadxml, or the %I file
    that the Schematic Editor passes to BOM scripts)
  * The compact text format itself (COMPONENTS: ... NETS: ...)

Only the Python standard library is used, so this runs inside KiCad's bundled Python.
"""
import re
import xml.etree.ElementTree as ET

from .rules import CRITICAL

# Single-pin nets that KiCad names "unconnected-(U1-RESET-Pad29)" are dropped to save
# tokens, unless they belong to a critical pin the "floating" rule cares about
# (same pattern as the rule). Pins with an intentional no-connect flag are always dropped.
KEEP_UNCONNECTED = CRITICAL


# Connector parts: KiCad "Connector*" libraries/footprints, or "CONN" in a third-party name
# (e.g. easyeda2kicad:CONN-SMD_HC-1.25-8PWT).
CONNECTOR = re.compile(r"(^|[:_\-])conn", re.I)


GND_PIN = re.compile(r"^(~\{)?([ADP]?GND|VSS[A-Z]?|EP|EPAD|PAD)\w*\}?$", re.I)


class NetlistFormatError(ValueError):
    """The input is not a netlist this tool can read."""


def parse_kicad_xml(path):
    """Return (comps, nets, meta).

    comps = [(ref, value, footprint)], nets = [(name, ["REF.PIN", ...])],
    meta  = {"power_pins": {net: {refs with a power_in pin on it}},
             "sink_pins":  {net: {refs with an open-collector/open-emitter pin on it}},
             "no_board":   {refs that never get a footprint: simulation sources, DNP,
                            "exclude from board"},
             "connectors": {refs from a Connector* library or with a Connector* footprint}}
    (KiCad writes pin types and properties into the XML; the compact text format has none.)
    """
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as e:
        raise NetlistFormatError(f"{path}: malformed XML ({e})") from e
    if root.tag != "export":
        raise NetlistFormatError(f"{path}: not a KiCad XML netlist (root <{root.tag}>)")
    comps, no_board, connectors, leds, resistors = [], set(), set(), set(), set()
    testbench = False
    for c in root.iter("comp"):
        if not c.get("ref"):
            continue
        value = (c.findtext("value") or "").strip().replace(" ", "_")
        footprint = (c.findtext("footprint") or "").strip()
        comps.append((c.get("ref"), value, footprint))
        props = {p.get("name"): p.get("value") for p in c.iter("property")}
        src = c.find("libsource")
        lib_part = f'{src.get("lib", "")}:{src.get("part", "")}' if src is not None else ""
        if CONNECTOR.search(lib_part) or CONNECTOR.search(footprint):
            connectors.add(c.get("ref"))
        fp_name = footprint.split(":", 1)[-1]
        if re.match(r"(Device|LED):LED", lib_part) or footprint.startswith(("LED_SMD:", "LED_THT:")):
            leds.add(c.get("ref"))
        if re.match(r"Device:R(_|$)", lib_part) or footprint.startswith("Resistor_") or fp_name.startswith("R_"):
            resistors.add(c.get("ref"))
        if props.get("Sim.Device") in ("V", "I"):
            testbench = True
        if (props.get("Sim.Device") in ("V", "I") or "exclude_from_board" in props
                or "dnp" in props):
            no_board.add(c.get("ref"))
    nets, power_pins, sink_pins, gnd_pins = [], {}, {}, set()
    nets_el = root.find("nets")
    for n in (nets_el.iter("net") if nets_el is not None else []):
        name = n.get("name") or ""
        nodes = [f'{x.get("ref")}.{x.get("pin")}' for x in n.iter("node")]
        types = [(x.get("ref"), x.get("pintype") or "") for x in n.iter("node")]
        # a net is ground if an IC's power pin on it is *named* GND/VSS (e.g. /GND_1+2)
        if any((x.get("pintype") or "").startswith("power_in") and
               GND_PIN.match(x.get("pinfunction") or "") for x in n.iter("node")):
            gnd_pins.add(name)
        if name.startswith("unconnected-"):
            pin_name = name[len("unconnected-("):].rsplit("-Pad", 1)[0]
            intentional = any("no_connect" in t for _r, t in types)
            if intentional or not KEEP_UNCONNECTED.search(pin_name.split("-", 1)[-1]):
                continue
        nets.append((name, nodes))
        pw = {r for r, t in types if t.startswith("power_in")}
        sk = {r for r, t in types if t.startswith(("open_collector", "open_emitter"))}
        if pw:
            power_pins[name] = pw
        if sk:
            sink_pins[name] = sk
    return comps, nets, {"power_pins": power_pins, "sink_pins": sink_pins, "no_board": no_board,
                         "connectors": connectors, "gnd_pins": gnd_pins, "leds": leds,
                         "resistors": resistors, "testbench": testbench}


def parse_text(text):
    """Parse the compact COMPONENTS/NETS text back into (comps, nets)."""
    if "COMPONENTS:" not in text or "NETS:" not in text:
        raise NetlistFormatError("not a compact netlist (missing COMPONENTS:/NETS: headers)")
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
            m = re.match(r"(\S+)\s+(.*?)\s+fp=(.*)$", line)
            if m:
                ref, value, fp = m.groups()
                comps.append((ref, value, "" if fp == "<none>" else fp))
        elif section == "n":
            if line.endswith(":"):                      # net with no nodes
                nets.append((line[:-1], []))
            else:
                name, _, rest = line.rpartition(": ")
                nets.append((name, rest.split()))
    return comps, nets


def to_text(comps, nets):
    """Render (comps, nets) in the exact training format."""
    t = "COMPONENTS:\n" + "\n".join(f"{r} {v} fp={fp or '<none>'}" for r, v, fp in comps)
    return t + "\nNETS:\n" + "\n".join(f"{n}: {' '.join(p)}" for n, p in nets)


def load(path):
    """Load a KiCad XML netlist or a compact .txt netlist -> (comps, nets, meta or None).

    KiCad's default s-expression netlist (.net) is rejected with a clear error instead of
    being misread as an empty board.
    """
    with open(path, "rb") as f:
        raw = f.read()
    if b"\x00" in raw[:4096]:
        raise NetlistFormatError(f"{path}: binary file, not a netlist")
    text = raw.decode("utf-8-sig", errors="replace")                    # -sig strips a BOM
    head = text.lstrip()[:200]
    if head.startswith("<"):
        return parse_kicad_xml(path)
    if head.startswith("(export"):
        raise NetlistFormatError(
            f"{path} is a KiCad s-expression netlist. Export XML instead: "
            "kicad-cli sch export netlist --format kicadxml -o netlist.xml board.kicad_sch")
    return (*parse_text(text), None)
