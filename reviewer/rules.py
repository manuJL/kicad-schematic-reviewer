"""Deterministic rule engine for the five reviewer rules.

These checks are exact graph tests on the netlist. They are the safety net of the
hybrid reviewer: instant, no GPU, and correct on everything a netlist can express.

Note on `decoupling`: a netlist does not say which capacitor belongs to which IC
(that is a placement question), so this rule reports the *supply rail* that has
fewer decoupling capacitors than ICs, not a guessed IC.
"""
import re

SUPPLY = re.compile(r"^/?(\+?\d+(\.\d+)?V\d*|\+?VCC|\+?VDD\w*|VBUS|\+?3V3|\+?5V)$", re.I)
GND = re.compile(r"^/?[ADP]?GND\w*$", re.I)
I2C = re.compile(r"SDA|SCL")
CRITICAL = re.compile(r"RESET|RST|\bEN\b|BOOT")


def _base(net):
    return net.split("/")[-1].upper()


def check(comps, nets):
    """Return a list of {"rule", "ref", "severity"} dicts, sorted by (rule, ref)."""
    refs_on = {n: {p.split(".")[0] for p in nodes} for n, nodes in nets}
    supplies = [n for n in refs_on if SUPPLY.match(n)]
    grounds = [n for n in refs_on if GND.match(n)]
    on_supply = set().union(*(refs_on[s] for s in supplies)) if supplies else set()
    on_gnd = set().union(*(refs_on[g] for g in grounds)) if grounds else set()
    issues = []

    # footprint: component with no footprint assigned
    for ref, _value, fp in comps:
        if not fp:
            issues.append({"rule": "footprint", "ref": ref, "severity": "medium"})

    for net, refs in refs_on.items():
        base = _base(net)
        # i2c_pullup: SDA/SCL net with no resistor that also sits on a supply rail
        if I2C.search(base) and not any(r.startswith("R") and r in on_supply for r in refs):
            issues.append({"rule": "i2c_pullup", "ref": net, "severity": "high"})
        # floating: RESET/EN/BOOT net touching only one component
        if CRITICAL.search(base) and len(refs) == 1:
            issues.append({"rule": "floating", "ref": next(iter(refs)), "severity": "medium"})

    # led_resistor: LED whose non-ground nets contain no resistor
    for ref, value, _fp in comps:
        if ref.startswith("D") and "LED" in value.upper():
            led_nets = [n for n, refs in refs_on.items() if ref in refs and n not in grounds]
            if not any(x.startswith("R") for n in led_nets for x in refs_on[n]):
                issues.append({"rule": "led_resistor", "ref": ref, "severity": "high"})

    # decoupling: rail with fewer capacitors-to-GND than ICs
    for rail in supplies:
        ics = [x for x in refs_on[rail] if x.startswith("U")]
        caps = [x for x in refs_on[rail] if x.startswith("C") and x in on_gnd]
        if ics and len(caps) < len(ics):
            issues.append({"rule": "decoupling", "ref": rail, "severity": "high"})

    issues.sort(key=lambda i: (i["rule"], i["ref"]))
    return issues
