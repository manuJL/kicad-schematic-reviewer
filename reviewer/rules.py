"""Deterministic rule engine for the five reviewer rules.

These checks are exact graph tests on the netlist. They are the safety net of the
hybrid reviewer: instant, no GPU, and correct on everything a netlist can express.

Notes
-----
* `decoupling`: a netlist does not say which capacitor belongs to which IC (that is a
  placement question), so this rule reports the *supply rail* that has fewer
  decoupling capacitors than ICs, not a guessed IC.
* Nets joined through 0-ohm resistors / jumpers are treated as one net.
* With a KiCad XML netlist, supply rails are the nets that feed `power_in` pins, and an
  IC counts toward a rail only if one of its power pins is on it. With the compact text
  format (no pin types) rails are recognised by name (+3V3, VCC, 3V3, ...).
* I2C lines that leave the board (connector, module, test point) with fewer than two
  on-board ICs are reported as `low`: the pull-ups may legitimately be off-board.

The heuristics were tuned on KiCad's official demo projects (see README, "Real boards").
"""
import re

# Supply rails: KiCad power-symbol style (+3V3, +5V_AON, +1V8) or names containing a
# supply token (VCC, VDD, 3V3, CSIA_I2C_VCC, FTDI_3V3 ...). Control/feedback nets such as
# VBUS_EN, 1V8_FB or 3V3_ISET are excluded.
SUPPLY_TOKEN = re.compile(r"(^|_)(VCC\w*|VDD\w*|VBUS|VSYS|VIO|VBAT|\d+V\d*|\d+\.\d+V)(_|$)", re.I)
NOT_SUPPLY = re.compile(r"(^|_)(EN|ENABLE|FB|SW|ISET|SENSE|DET|PG|PGOOD|GOOD|OK|ADC|MON|CTRL|SEL)(_|$)", re.I)
GND = re.compile(r"(^|/|_)([ADPSC]?GND\w*|VSS\w*|0V)$", re.I)
I2C = re.compile(r"(?<![A-Z])(SDA|SCL)(?![A-Z])")          # not SCLK, SUSCLK, ...
CRITICAL = re.compile(r"(?<![A-Z])(N?RESET|N?RST|EN|CHIP_EN|BOOT\d?)(?![A-Z])")
ZERO_OHM = re.compile(r"^(R_)?0(R|E|Ω|OHM)?(_\w+)?$", re.I)
OFF_BOARD = re.compile(r"^(J|P|CN|X|TP|MODULE|CON)\d*", re.I)
IC_REF = re.compile(r"^(U|IC)\d+")
RES_REF = re.compile(r"^(R|RN)\d+")
CAP_REF = re.compile(r"^C\d+")
LED_REF = re.compile(r"^(D|LED)\d+")


def _base(net):
    return net.split("/")[-1].upper()


def is_supply(net, power_pins=None):
    """Name-based supply detection; with pin types, the net must also feed a power_in pin."""
    base = _base(net)
    if NOT_SUPPLY.search(base) or GND.match(net):
        return False
    named = base.startswith("+") or bool(SUPPLY_TOKEN.search(base))
    if power_pins is not None:
        # must feed a power_in pin AND look like a rail (excludes e.g. DDR ZQ calibration nets)
        return net in power_pins and (named or base.startswith("NET-("))
    return base.startswith("+") or bool(SUPPLY_TOKEN.fullmatch(base) or re.fullmatch(
        r"\+?(VCC|VDD|VBUS|VSYS|VBAT|\d+V\d*|\d+\.\d+V)", base, re.I))


def _merge_zero_ohm(comps, nets):
    """Union nets that are bridged by a 0-ohm resistor or a jumper."""
    val = {r: v for r, v, _ in comps}
    parent = {n: n for n, _ in nets}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    ref_nets = {}
    for n, nodes in nets:
        for p in nodes:
            ref_nets.setdefault(p.split(".")[0], set()).add(n)
    for ref, ns in ref_nets.items():
        v = val.get(ref, "")
        if (RES_REF.match(ref) and ZERO_OHM.match(v)) or ref.startswith("JP"):
            ns = list(ns)
            for other in ns[1:]:
                parent[find(other)] = find(ns[0])
    return find


def check(comps, nets, meta=None):
    """Return a list of {"rule", "ref", "severity"} dicts, sorted by (rule, ref).

    `meta` is the optional third value from convert.parse_kicad_xml (pin types).
    """
    meta = meta or {}
    power_pins = meta.get("power_pins") or None   # no pin types -> fall back to names
    sink_pins = meta.get("sink_pins") or {}
    no_board = meta.get("no_board") or set()
    refs_on = {n: {p.split(".")[0] for p in nodes} for n, nodes in nets}
    supplies = [n for n in refs_on if is_supply(n, power_pins)]
    grounds = [n for n in refs_on if GND.match(n)]
    # Pull-up targets: real rails plus anything *named* like a supply (e.g. CSIA_I2C_VCC,
    # a connector-fed rail with no power_in pin on the board).
    pullup_rails = set(supplies) | {n for n in refs_on if is_supply(n)}
    on_supply = set().union(*(refs_on[s] for s in pullup_rails)) if pullup_rails else set()
    on_gnd = set().union(*(refs_on[g] for g in grounds)) if grounds else set()

    # refs reachable on each merged (0-ohm-bridged) net group
    find = _merge_zero_ohm(comps, nets)
    group_refs = {}
    for n, refs in refs_on.items():
        group_refs.setdefault(find(n), set()).update(refs)

    issues = []

    # footprint: component with no footprint assigned (simulation sources / DNP skipped).
    # If *no* part has a footprint it is a simulation-only schematic: report it once.
    missing = [ref for ref, _v, fp in comps if not fp and ref not in no_board]
    if len(missing) > 3 and len(missing) == len([r for r, _v, _f in comps if r not in no_board]):
        issues.append({"rule": "footprint", "ref": "(all parts)", "severity": "low"})
    else:
        for ref in missing:
            issues.append({"rule": "footprint", "ref": ref, "severity": "medium"})

    for net, refs in refs_on.items():
        base = _base(net)
        # i2c_pullup: SDA/SCL net group with no resistor that also sits on a supply rail
        if I2C.search(base):
            group = group_refs[find(net)]
            if not any(RES_REF.match(r) and r in on_supply for r in group):
                ics = [r for r in group if IC_REF.match(r)]
                off_board = any(OFF_BOARD.match(r) for r in group)
                severity = "low" if (off_board and len(ics) < 2) else "high"
                issues.append({"rule": "i2c_pullup", "ref": net, "severity": severity})
        # floating: RESET/EN/BOOT net touching only one component
        if CRITICAL.search(base) and len(refs) == 1 and not OFF_BOARD.match(next(iter(refs))):
            issues.append({"rule": "floating", "ref": next(iter(refs)), "severity": "medium"})

    # led_resistor: LED whose non-ground nets contain no resistor
    for ref, value, _fp in comps:
        if LED_REF.match(ref) and "LED" in value.upper():
            led_nets = [n for n, refs in refs_on.items() if ref in refs and n not in grounds]
            if not any(RES_REF.match(x) for n in led_nets for x in group_refs[find(n)]):
                # Driven by an open-collector/current-sink pin (LED driver, PMIC): often
                # constant-current, so only ask the designer to confirm.
                sink = any(sink_pins.get(n, set()) - {ref} for n in led_nets)
                issues.append({"rule": "led_resistor", "ref": ref,
                               "severity": "low" if sink else "high"})

    # decoupling: rail with fewer capacitors-to-GND than ICs
    for rail in supplies:
        ics = [x for x in refs_on[rail] if IC_REF.match(x)
               and (power_pins is None or x in power_pins.get(rail, ()))]
        caps = [x for x in refs_on[rail] if CAP_REF.match(x) and x in on_gnd]
        if ics and len(caps) < len(ics):
            issues.append({"rule": "decoupling", "ref": rail, "severity": "high"})

    issues.sort(key=lambda i: (i["rule"], i["ref"]))
    return issues
