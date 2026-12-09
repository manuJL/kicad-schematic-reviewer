"""Schematic Editor integration through KiCad's BOM-generator hook (KiCad 7/8/9).

Schematic Editor -> Tools -> Generate Legacy Bill of Materials (older: Generate BOM) -> "+"
Command line:
    python3 "/path/to/kicad-schematic-reviewer/kicad_plugin/bom_hook.py" "%I" "%O"
KiCad passes the open schematic's XML netlist as %I and shows this script's output.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))          # repo root (development checkout)
sys.path.insert(0, os.path.join(HERE, "plugins"))  # packaged copy

from reviewer.convert import parse_kicad_xml  # noqa: E402
from reviewer.review import format_report, review_netlist  # noqa: E402

xml_in, out_base = sys.argv[1], sys.argv[2]
comps, nets, meta = parse_kicad_xml(xml_in)
issues, notes = review_netlist(comps, nets, meta=meta)
report = format_report(issues, notes)
with open(out_base + "_review.txt", "w", encoding="utf-8") as f:
    f.write(report + "\n")
print(report)
print(f"\nSaved to {out_base}_review.txt")
