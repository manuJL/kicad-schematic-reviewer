"""Deterministic rule engine for the five reviewer rules.

These checks are exact graph tests on the netlist. They are the safety net of the
hybrid reviewer: instant, no GPU, and correct on everything a netlist can express.

Notes
-----
* `decoupling`: a netlist does not say which capacitor belongs to which IC (that is a
  placement question), so this rule reports the *supply rail* that has fewer
  decoupling capacitors than ICs powered from it, not a guessed IC.
* With a KiCad XML netlist, supply rails are the nets that feed `power_in` pins, and an
  IC counts toward a rail only if one of its power pins is on it. With the compact text
  format (no pin types) rails are recognised by name (+3V3, VCC, P1V8, -5V, ...).
* Nets joined through 0-ohm resistors or 2-pin jumpers are treated as one net; the
  0-ohm part itself never counts as a pull-up or series resistor.
* I2C lines that leave the board (connector, module, test point) with fewer than two
  on-board ICs are reported as `low`: the pull-ups may legitimately be off-board.
* LEDs driven by an open-collector / current-sink pin are reported as `low`.

The heuristics were tuned on KiCad's official demo projects (see README, "Real boards").
"""
import re

# ---------------------------------------------------------------- net classification
# A supply token: VCC, VDD, VDDA, VIN, VBUS, VBAT, VEE, VAA, 3V3, 1V8, P3V3, P0V85, -5V,
# 5VREG, 3.3V ... delimited by start/end, "_" or "." (hierarchical bus members).
SUPPLY_TOKEN = re.compile(
    r"(^|[_.])[+-]?(VCC\w*|[ADP]?VDD\w*|VIN|VBUS|VSYS|VIO|VBAT|VEE|VAA|"
    r"P?\d+V\d*(REG)?|\d+\.\d+V)([_.]|$)", re.I)
# Control / signal nets that merely mention a voltage (VBUS_EN, 1V8_FB, 12V_BOOT, FAN_PWM_5V).
NOT_SUPPLY = re.compile(
    r"(^|[_.])(EN|ENABLE|FB|SW|ISET|SENSE|DET|PG|PGOOD|GOOD|OK|ADC|MON|CTRL|SEL|BOOT|PHASE|"
    r"MODE\d*|PEN|PWM|TACH|IRQ|INT|ZQ\d*|REF|VREF|ID|FLG|DIS|TX|RX|SCL|SDA|LED\w*)([_.]|$)", re.I)
GND = re.compile(r"(^|_)([ADPSC]?GND[\w+\-]*|VSS[\w+\-]*|0V)$", re.I)
I2C = re.compile(r"(?<![A-Z])(SDA|SCL)(?![A-Z])")          # not SCLK, SUSCLK, ...
# Shared with convert.py (which keeps single-pin nets of these pins).
# EN and RUN only as a whole token (not UART_TX_EN or MOTOR_RUN).
CRITICAL = re.compile(
    r"(?<![A-Z])(N?RESET|RESETN|N?RSTN?|CHIP_EN|CHIP_PU|BOOT\d?|BOOTSEL|MCLR|XRES)(?![A-Z])"
    r"|(?<![A-Z_])(EN|RUN)(?![A-Z_])", re.I)

# ---------------------------------------------------------------- part classification
ZERO_OHM = re.compile(r"^(R_)?0(\.0+)?(R0?|E|Ω|OHMS?)?(_\w+)?$", re.I)
OFF_BOARD = re.compile(r"^(J|P|CN|X|TP|CON|MODULE)\d+$", re.I)
IC_REF = re.compile(r"^(U|IC)\d+$")
RES_REF = re.compile(r"^(R|RN)\d+$")
CAP_REF = re.compile(r"^C\d+$")
LED_REF = re.compile(r"^(D|LED)\d+$")
JUMPER_REF = re.compile(r"^(JP|SB)\d+$")
# Modules and protection arrays carry their own decoupling / need none.
NOT_DECOUPLED = re.compile(
    r"pico|xiao|supermini|devkit|pro_?micro|feather|_mini\b|"
    r"usblc6|prtr5v0|tpd\d|esd|tvs", re.I)


def _base(net):
    return net.split("/")[-1].upper()


def is_ground(net):
    return bool(GND.search(_base(net)))


def is_supply(net, power_pins=None):
    """Supply-rail test. With pin types: feeds a power_in pin and is not ground/control."""
    base = _base(net)
    if is_ground(net) or NOT_SUPPLY.search(base):
        return False
    named = base.startswith(("+", "-")) or "_+" in base or bool(SUPPLY_TOKEN.search(base))
    if power_pins is not None:
        # feeds a power_in pin AND looks like a rail (or is an auto-named net, e.g. Net-(U3-VOUT))
        return net in power_pins and (named or base.startswith("NET-("))
    return named


def _merge_bridged(comps, nets):
    """Union nets bridged by a 0-ohm resistor or a 2-pin jumper; return find()."""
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
        zero = RES_REF.match(ref) and ZERO_OHM.match(val.get(ref, ""))
        jumper = JUMPER_REF.match(ref) and len(ns) == 2
        if zero or jumper:
            ns = sorted(ns)
            for other in ns[1:]:
                parent[find(other)] = find(ns[0])
    return find


def check(comps, nets, meta=None):
    """Return a list of {"rule", "ref", "severity"} dicts, sorted and de-duplicated.

    `meta` is the optional third value from convert.parse_kicad_xml (pin types, DNP, ...).
    """
    meta = meta or {}
    power_pins = meta.get("power_pins") or None   # no pin types -> fall back to names
    sink_pins = meta.get("sink_pins") or {}
    no_board = meta.get("no_board") or set()
    connectors = meta.get("connectors") or set()
    gnd_pins = meta.get("gnd_pins") or set()
    leds = meta.get("leds") or set()
    resistors = meta.get("resistors") or set()
    testbench = bool(meta.get("testbench"))
    val = {r: v for r, v, _ in comps}
    fpname = {r: (f.split(":", 1)[-1]) for r, _v, f in comps}
    powered = set().union(*power_pins.values()) if power_pins else set()

    def off_board(ref):
        return bool(OFF_BOARD.match(ref)) or ref in connectors

    def real_resistor(ref):
        return (bool(RES_REF.match(ref)) or ref in resistors) and not ZERO_OHM.match(val.get(ref, ""))

    def is_led(ref):
        if ref in powered:              # addressable LEDs (WS2812...) have supply pins
            return False
        return ref in leds or (bool(LED_REF.match(ref)) and "LED" in val.get(ref, "").upper())

    refs_on = {n: {p.split(".")[0] for p in nodes} for n, nodes in nets}
    supplies = [n for n in refs_on if is_supply(n, power_pins)]
    grounds = {n for n in refs_on if is_ground(n) or n in gnd_pins}
    # Pull-up targets: real rails plus anything *named* like a supply (e.g. CSIA_I2C_VCC,
    # a connector-fed rail with no power_in pin on the board).
    pullup_rails = set(supplies) | {n for n in refs_on if is_supply(n)}
    on_supply = set().union(*(refs_on[s] for s in pullup_rails)) if pullup_rails else set()
    on_gnd = set().union(*(refs_on[g] for g in grounds)) if grounds else set()

    find = _merge_bridged(comps, nets)
    group_refs = {}
    for n, refs in refs_on.items():
        group_refs.setdefault(find(n), set()).update(refs)

    issues = {}

    def add(rule, ref, severity):
        key = (rule, ref)
        order = {"low": 0, "medium": 1, "high": 2}
        if key not in issues or order[severity] > order[issues[key]]:
            issues[key] = severity

    # footprint: component with no footprint (simulation sources / DNP skipped).
    # If *no* part has a footprint it is a simulation-only schematic: report it once.
    board_parts = [r for r, _v, _f in comps if r not in no_board]
    missing = [ref for ref, _v, fp in comps if not fp and ref not in no_board]
    if testbench or (len(missing) > 3 and len(missing) == len(board_parts)):
        if missing:
            add("footprint", "(all parts)" if len(missing) == len(board_parts) else "(simulation parts)", "low")
    elif False:
        add("footprint", "(all parts)", "low")
    else:
        for ref in missing:
            add("footprint", ref, "medium")

    for net, refs in refs_on.items():
        base = _base(net)
        # i2c_pullup: SDA/SCL net group with no real resistor that also sits on a supply rail
        if I2C.search(base):
            group = group_refs[find(net)]
            if not any(real_resistor(r) and r in on_supply for r in group):
                ics = [r for r in group if IC_REF.match(r)]
                leaves = any(off_board(r) for r in group)
                add("i2c_pullup", net, "low" if (leaves and len(ics) < 2) else "high")
        # floating: RESET/EN/BOOT net touching only one component
        if CRITICAL.search(base) and len(refs) == 1:
            ref = next(iter(refs))
            if not off_board(ref):
                add("floating", ref, "medium")

    # led_resistor: LED whose non-ground nets contain no real series resistor
    for ref, _value, _fp in comps:
        if is_led(ref):
            led_nets = [n for n, refs in refs_on.items() if ref in refs and n not in grounds]
            # the series resistor sits on the LED's signal side; a resistor elsewhere on the
            # supply rail (e.g. an I2C pull-up) does not limit this LED's current
            signal = [n for n in led_nets if n not in pullup_rails]
            if not any(real_resistor(x) for n in signal for x in group_refs[find(n)]):
                # Open-collector / current-sink driver (LED driver, PMIC): often
                # constant-current, so only ask the designer to confirm.
                sink = any(sink_pins.get(n, set()) - {ref} for n in led_nets)
                # Series LED string (LED wired to another LED): normally driven by a
                # constant-current LED driver.
                string = any(is_led(x) for n in led_nets for x in refs_on[n] if x != ref)
                add("led_resistor", ref, "low" if (sink or string) else "high")

    # decoupling: rail with fewer capacitors-to-GND than ICs powered from it
    for rail in ([] if testbench else supplies):     # SPICE testbenches have no real rails
        ics = [x for x in refs_on[rail] if IC_REF.match(x)
               and (power_pins is None or x in power_pins.get(rail, ()))
               and not NOT_DECOUPLED.search(f"{val.get(x, '')} {fpname.get(x, '')}")]
        caps = [x for x in refs_on[rail] if CAP_REF.match(x) and x in on_gnd]
        if ics and len(caps) < len(ics):
            add("decoupling", rail, "high")

    return [{"rule": r, "ref": ref, "severity": s} for (r, ref), s in sorted(issues.items())]
