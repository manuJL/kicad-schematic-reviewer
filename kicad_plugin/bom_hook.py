"""Schematic Editor integration through KiCad's BOM-generator hook (KiCad 7, 8, 9, 10).

Schematic Editor -> Tools -> Generate Legacy Bill of Materials (older: Generate BOM) -> "+"
Command line:
    python3 "/path/to/kicad-schematic-reviewer/kicad_plugin/bom_hook.py" "%I" "%O"
KiCad passes the open schematic's XML netlist as %I and shows this script's output.
"""
import os
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
# dev checkout (repo/kicad_plugin/bom_hook.py) or packaged copy (plugins/bom_hook.py, plugins/reviewer/)
for p in (os.path.dirname(HERE), os.path.join(HERE, "plugins"), HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

from reviewer.convert import parse_kicad_xml  # noqa: E402
from reviewer.review import format_report, review_netlist  # noqa: E402

if len(sys.argv) < 3:
    sys.exit('usage: bom_hook.py "%I" "%O"   (set this as the BOM generator command line in KiCad)')
xml_in, out_base = sys.argv[1], sys.argv[2]
try:
    comps, nets, meta = parse_kicad_xml(xml_in)
except Exception as e:  # noqa: BLE001   KiCad shows this text in a dialog: no traceback
    sys.exit(f"Schematic review failed: could not read the netlist ({e})")
if not comps:
    sys.exit("Schematic review: the schematic has no components.")
issues, notes = review_netlist(comps, nets, meta=meta)
report = format_report(issues, notes)
print(report)
try:
    os.makedirs(os.path.dirname(os.path.abspath(out_base)), exist_ok=True)
    with open(out_base + "_review.txt", "w", encoding="utf-8") as f:
        f.write(report + "\n")
    print(f"\nSaved to {out_base}_review.txt")
except OSError as e:
    print(f"\n(Could not save the report: {e})")
