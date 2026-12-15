"""Hybrid reviewer: rule engine + fine-tuned model, plus a command-line interface.

Usage:
    python -m reviewer.review board.kicad_sch        # needs kicad-cli (KiCad 7+)
    python -m reviewer.review netlist.xml            # KiCad XML netlist
    python -m reviewer.review netlist.txt            # compact COMPONENTS/NETS text
    python -m reviewer.review board.kicad_sch --rules-only --json --fail-on high

Exit codes: 0 = no issues at or above --fail-on, 1 = issues found, 2 = error.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from .convert import load, to_text
from .llm import ModelOutputError, ask_model
from .rules import check

SEVERITIES = ("low", "medium", "high")
__version__ = "0.2.1.dev0"


def find_kicad_cli():
    # On Windows/macOS kicad-cli is usually next to the KiCad executable, not on PATH.
    return shutil.which("kicad-cli") or next(
        (c for c in (os.path.join(os.path.dirname(sys.executable), n)
                     for n in ("kicad-cli", "kicad-cli.exe")) if os.path.isfile(c)), None)


def export_xml(sch_path, out_dir=None):
    """Export a .kicad_sch to a KiCad XML netlist with kicad-cli; return the file path."""
    cli = find_kicad_cli()
    if not cli:
        raise RuntimeError("kicad-cli not found. Install KiCad 7+ or pass an exported XML netlist.")
    out_dir = out_dir or tempfile.mkdtemp(prefix="kicad_review_")
    out = os.path.join(out_dir, "netlist.xml")
    try:  # absolute path: a file name starting with "-" must not be read as an option
        r = subprocess.run([cli, "sch", "export", "netlist", "--format", "kicadxml", "-o", out,
                            os.path.abspath(sch_path)], capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        raise RuntimeError("kicad-cli netlist export took longer than 5 minutes") from None
    if r.returncode != 0 or not os.path.isfile(out):
        msg = (r.stderr or r.stdout or "").strip()
        raise RuntimeError(f"kicad-cli netlist export failed (exit {r.returncode}): {msg}")
    return out


# The model was trained with a 1,536-token context (prompt + answer). Keep room for the
# system prompt and the answer.
MAX_MODEL_TOKENS = 1100
_PIECES = re.compile(r"[A-Za-z]+|\d|[^\sA-Za-z\d]|\n")


def estimate_tokens(text):
    """Estimated Qwen tokens. Netlists are dense: every digit and symbol is its own token, so the
    usual "3.5 characters per token" undercounts netlist text by more than 2x."""
    return sum(1 if len(w) == 1 else 1 + len(w) // 5 for w in _PIECES.findall(text))


KNOWN_RULES = ("decoupling", "i2c_pullup", "led_resistor", "footprint", "floating")


def _clean_ai_issue(i, known_refs):
    """Validate a model-produced issue, or return None.

    The v1 model was trained on synthetic boards only. On real KiCad boards its decoupling
    and I2C findings were unreliable (see README, "The AI model on real boards"), so AI
    findings are kept only if they name a known rule and a part or net that exists, and
    they are always shown as low-severity, unverified suggestions.
    """
    if not isinstance(i, dict):
        return None
    rule, ref = i.get("rule"), i.get("ref")
    if rule not in KNOWN_RULES or not isinstance(ref, (str, int)) or str(ref) not in known_refs:
        return None
    return {"rule": rule, "ref": str(ref), "severity": "low", "source": "ai"}


def review_netlist(comps, nets, use_llm=True, meta=None):
    """Rules are authoritative; the model adds anything the rules did not report."""
    issues = [dict(i, source="rules") for i in check(comps, nets, meta)]
    notes = []
    text = to_text(comps, nets)
    if use_llm and estimate_tokens(text) > MAX_MODEL_TOKENS:
        notes.append(f"Board too large for the AI model (~{estimate_tokens(text)} tokens; it was trained "
                     f"on boards up to ~{MAX_MODEL_TOKENS}). Rules only.")
        use_llm = False
    if use_llm:
        try:
            llm = ask_model(text)
        except ModelOutputError as e:
            llm = None
            notes.append(f"AI model gave an answer that is not valid JSON ({e}). Rules only.")
        else:
            if llm is None:
                notes.append("AI model unavailable (is Ollama running with 'kicad-reviewer'?). Rules only.")
        if llm is not None:
            seen = {(i["rule"], i["ref"]) for i in issues}
            rule_flagged = {i["rule"] for i in issues}
            known_refs = {r for r, _v, _f in comps} | {n for n, _p in nets}
            for raw in llm:
                i = _clean_ai_issue(raw, known_refs)
                if i is None:
                    continue
                key = (i["rule"], i["ref"])
                # The v1 model reports decoupling per IC while the rules report it per rail.
                if key in seen or (i["rule"] == "decoupling" and "decoupling" in rule_flagged):
                    continue
                seen.add(key)
                issues.append(i)
    return issues, notes


def review_path(path, use_llm=True):
    tmp = None
    try:
        if path.lower().endswith(".kicad_sch"):
            tmp = tempfile.mkdtemp(prefix="kicad_review_")
            path = export_xml(path, tmp)
        comps, nets, meta = load(path)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    if not comps:   # a broken or empty export must not pass as "No issues found"
        raise ValueError("the netlist has no components (empty schematic or failed export)")
    return review_netlist(comps, nets, use_llm, meta)


EXPLAIN = {
    "decoupling": "add a 100 nF capacitor to GND close to each IC supply pin",
    "i2c_pullup": "add a pull-up resistor (2.2k-10k) from this line to the supply",
    "led_resistor": "add a series resistor to limit the LED current",
    "footprint": "assign a footprint before generating the PCB",
    "floating": "tie this RESET/EN/BOOT pin to a defined level (e.g. 10k pull-up)",
}

AI_HINT = "AI suggestion (unverified): check manually"

LOW_HINT = {
    "i2c_pullup": "line leaves the board; make sure pull-ups exist on the other side",
    "led_resistor": "LED string or open-collector/sink drive; OK if the driver is constant-current",
    "footprint": "no part has a footprint: simulation-only schematic?",
}


def format_report(issues, notes=()):
    lines = list(notes)
    if not issues:
        lines.append("No issues found.")
    for i in issues:
        rule, ref = str(i.get("rule", "?")), str(i.get("ref", "?"))
        sev = str(i.get("severity", "medium"))
        if i.get("source") == "ai":
            hint = AI_HINT
        else:
            hint = (LOW_HINT.get(rule) if sev == "low" else None) or EXPLAIN.get(rule, "")
        lines.append(f"[{sev.upper():6}] {rule:13} {ref:14} ({i.get('source', '?')}) - {hint}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Review a KiCad schematic for common mistakes.")
    ap.add_argument("path", help=".kicad_sch, KiCad XML netlist, or compact .txt netlist")
    ap.add_argument("--rules-only", action="store_true", help="do not call the AI model")
    ap.add_argument("--json", action="store_true", help="print JSON instead of a text report")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    ap.add_argument("--fail-on", choices=SEVERITIES, default="low",
                    help="lowest severity that makes the exit code 1 (default: low)")
    a = ap.parse_args(argv)
    try:
        issues, notes = review_path(a.path, use_llm=not a.rules_only)
    except Exception as e:  # noqa: BLE001 - report any failure as exit code 2
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(json.dumps({"issues": issues, "notes": notes}, indent=2) if a.json
          else format_report(issues, notes))
    threshold = SEVERITIES.index(a.fail_on)
    return 1 if any(SEVERITIES.index(i["severity"]) >= threshold for i in issues) else 0


if __name__ == "__main__":
    sys.exit(main())
