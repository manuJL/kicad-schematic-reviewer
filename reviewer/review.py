"""Hybrid reviewer: rule engine + fine-tuned model, plus a command-line interface.

Usage:
    python -m reviewer.review board.kicad_sch        # needs kicad-cli on PATH
    python -m reviewer.review netlist.xml            # KiCad XML netlist
    python -m reviewer.review netlist.txt            # compact COMPONENTS/NETS text
    python -m reviewer.review board.kicad_sch --rules-only --json
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

from .convert import load, to_text
from .llm import ask_model
from .rules import check


def export_xml(sch_path):
    """Export a .kicad_sch to a KiCad XML netlist using kicad-cli."""
    # On Windows/macOS kicad-cli is usually next to the KiCad executable, not on PATH.
    cli = shutil.which("kicad-cli") or next(
        (c for c in (os.path.join(os.path.dirname(sys.executable), n) for n in ("kicad-cli", "kicad-cli.exe"))
         if os.path.isfile(c)), None)
    if not cli:
        raise RuntimeError("kicad-cli not found. Install KiCad 7+ or pass an exported XML netlist.")
    out = os.path.join(tempfile.gettempdir(), "kicad_review_netlist.xml")
    subprocess.run([cli, "sch", "export", "netlist", "--format", "kicadxml", "-o", out, sch_path],
                   check=True, capture_output=True)
    return out


def review_netlist(comps, nets, use_llm=True):
    """Rules are authoritative; the model adds anything the rules did not report."""
    issues = [dict(i, source="rules") for i in check(comps, nets)]
    notes = []
    if use_llm:
        llm = ask_model(to_text(comps, nets))
        if llm is None:
            notes.append("AI model unavailable (is Ollama running with 'kicad-reviewer'?). Rules only.")
        else:
            seen = {(i["rule"], i["ref"]) for i in issues}
            flagged_rules = {i["rule"] for i in issues}
            for i in llm:
                key = (i.get("rule"), i.get("ref"))
                # The model reports decoupling per IC; the rules report it per rail. Skip duplicates.
                if key in seen or (i.get("rule") == "decoupling" and "decoupling" in flagged_rules):
                    continue
                issues.append({"rule": i["rule"], "ref": i["ref"],
                               "severity": i.get("severity", "medium"), "source": "ai"})
    return issues, notes


def review_path(path, use_llm=True):
    if path.endswith(".kicad_sch"):
        path = export_xml(path)
    comps, nets = load(path)
    return review_netlist(comps, nets, use_llm)


EXPLAIN = {
    "decoupling": "add a 100 nF capacitor to GND close to each IC supply pin",
    "i2c_pullup": "add a pull-up resistor (2.2k-10k) from this line to the supply",
    "led_resistor": "add a series resistor to limit the LED current",
    "footprint": "assign a footprint before generating the PCB",
    "floating": "tie this RESET/EN/BOOT pin to a defined level (e.g. 10k pull-up)",
}


def format_report(issues, notes=()):
    lines = list(notes)
    if not issues:
        lines.append("No issues found.")
    for i in issues:
        hint = EXPLAIN.get(i["rule"], "")
        lines.append(f"[{i['severity'].upper():6}] {i['rule']:13} {i['ref']:14} ({i['source']}) - {hint}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Review a KiCad schematic for common mistakes.")
    ap.add_argument("path", help=".kicad_sch, KiCad XML netlist, or compact .txt netlist")
    ap.add_argument("--rules-only", action="store_true", help="do not call the AI model")
    ap.add_argument("--json", action="store_true", help="print JSON instead of a text report")
    a = ap.parse_args(argv)
    issues, notes = review_path(a.path, use_llm=not a.rules_only)
    print(json.dumps({"issues": issues, "notes": notes}, indent=2) if a.json
          else format_report(issues, notes))
    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main())
