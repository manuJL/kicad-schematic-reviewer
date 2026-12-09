"""PCB Editor toolbar button: review the board's schematic and select the problem footprints.

Uses the pcbnew ActionPlugin API (KiCad 6-9; deprecated in KiCad 9 in favour of the IPC API).
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)                                    # packaged: plugins/reviewer/
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))  # development checkout: repo root

import pcbnew  # noqa: E402
import wx  # noqa: E402

from reviewer.review import export_xml, format_report, review_path  # noqa: E402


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
        except Exception as e:  # kicad-cli missing, export failed, ...
            issues, notes = [], [f"Review failed: {e}"]
        finally:
            wx.EndBusyCursor()
        selected = 0
        for i in issues:
            fp = board.FindFootprintByReference(i["ref"])
            if fp:
                fp.SetSelected()
                selected += 1
        pcbnew.Refresh()
        footer = f"\n\n{selected} footprint(s) selected on the board." if selected else ""
        wx.MessageBox(format_report(issues, notes) + footer, "AI Schematic Review")


SchematicReviewer().register()
