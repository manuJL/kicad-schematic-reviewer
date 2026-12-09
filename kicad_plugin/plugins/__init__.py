"""PCB Editor toolbar button: review the board's schematic and select the problem footprints.

Uses the pcbnew ActionPlugin (SWIG) API: works in KiCad 8, 9 and 10. KiCad 11 removes it
in favour of the IPC API, so this entry point is limited to KiCad < 11 in metadata.json.
"""
import os
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
# Packaged copy (plugins/reviewer/) first; fall back to a development checkout.
for p in (REPO, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

import pcbnew  # noqa: E402
import wx  # noqa: E402

from reviewer.review import format_report, review_path  # noqa: E402


class SchematicReviewer(pcbnew.ActionPlugin):
    def defaults(self):
        self.name = "AI Schematic Review"
        self.category = "Design Review"
        self.description = ("Check the schematic for missing decoupling caps, I2C pull-ups, "
                            "LED resistors, footprints and floating RESET/EN/BOOT pins")
        self.show_toolbar_button = True
        self.icon_file_name = os.path.join(HERE, "icon.png")

    def Run(self):
        board = pcbnew.GetBoard()
        sch = os.path.splitext(board.GetFileName())[0] + ".kicad_sch"
        if not os.path.isfile(sch):
            wx.MessageBox(f"Schematic not found:\n{sch}\n\nSave the project first.",
                          "AI Schematic Review", wx.ICON_WARNING)
            return
        wx.BeginBusyCursor()
        try:
            issues, notes = review_path(sch)
        except Exception as e:  # noqa: BLE001 - kicad-cli missing, export failed, ...
            issues, notes = [], [f"Review failed: {e}"]
        finally:
            wx.EndBusyCursor()
        selected = 0
        try:
            for fp in board.GetFootprints():
                fp.ClearSelected()
            for i in issues:
                fp = board.FindFootprintByReference(str(i.get("ref", "")))
                if fp:
                    fp.SetSelected()
                    selected += 1
            pcbnew.Refresh()
            report = format_report(issues, notes)
        except Exception as e:  # noqa: BLE001
            report = f"Review finished but the report could not be shown: {e}"
        footer = f"\n\n{selected} footprint(s) selected on the board." if selected else ""
        wx.MessageBox(report + footer, "AI Schematic Review")


SchematicReviewer().register()
