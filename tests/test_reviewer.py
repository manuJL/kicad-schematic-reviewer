import json
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)
import tempfile  # noqa: E402
from unittest import mock  # noqa: E402

from reviewer import review  # noqa: E402
from reviewer.convert import NetlistFormatError, load, parse_text, to_text  # noqa: E402
from reviewer.rules import check, is_ground, is_supply  # noqa: E402


def _tmp(text, suffix):
    f = tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False, encoding="utf-8")
    f.write(text)
    f.close()
    return f.name


class TestReviewer(unittest.TestCase):
    def test_kicad_xml_example(self):
        comps, nets, meta = load(os.path.join(ROOT, "examples/esp32_sensor_board.xml"))
        found = {(i["rule"], i["ref"]) for i in check(comps, nets, meta)}
        self.assertEqual(found, {("footprint", "U3"), ("i2c_pullup", "/I2C_SCL"),
                                 ("led_resistor", "D1"), ("floating", "U1"),
                                 ("decoupling", "+3V3")})
        # unconnected non-critical pins are dropped, critical ones kept
        names = [n for n, _ in nets]
        self.assertIn("unconnected-(U1-EN-Pad3)", names)
        self.assertNotIn("unconnected-(U1-IO0-Pad25)", names)

    def test_text_round_trip(self):
        row = json.loads(open(os.path.join(ROOT, "data/test.jsonl")).readline())
        comps, nets = parse_text(row["netlist"])
        self.assertEqual(to_text(comps, nets), row["netlist"])

    def test_clean_board(self):
        comps = [("U1", "ATmega328P", "fp"), ("C1", "100nF", "fp"), ("R1", "4.7k", "fp"),
                 ("R2", "4.7k", "fp")]
        nets = [("+5V", ["U1.1", "C1.1", "R1.2", "R2.2"]), ("GND", ["U1.2", "C1.2"]),
                ("SDA", ["U1.27", "R1.1"]), ("SCL", ["U1.28", "R2.1"])]
        self.assertEqual(check(comps, nets), [])


    # ---- regression tests for the code review (2026-12-09) ----
    def test_sexpr_netlist_is_rejected_not_clean(self):
        path = _tmp('(export (version "E") (components) (nets))', ".net")
        with self.assertRaises(NetlistFormatError):
            load(path)

    def test_headerless_text_is_rejected(self):
        with self.assertRaises(NetlistFormatError):
            parse_text("U1 foo fp=bar")

    def test_xml_with_bom(self):
        xml = open(os.path.join(ROOT, "examples/esp32_sensor_board.xml"), encoding="utf-8").read()
        comps, nets, meta = load(_tmp("\ufeff" + xml, ".xml"))
        self.assertEqual(len(check(comps, nets, meta)), 5)

    def test_hierarchical_and_suffixed_ground(self):
        for g in ("/sub/GND", "SIG_GND", "PSADC_AGND", "GNDA", "VSS"):
            self.assertTrue(is_ground(g), g)
        comps = [("U1", "X", "fp"), ("C1", "100nF", "fp")]
        nets = [("+3V3", ["U1.1", "C1.1"]), ("/sub/GND", ["U1.2", "C1.2"])]
        self.assertEqual(check(comps, nets), [])

    def test_rail_names(self):
        for n in ("P3V3", "P1V8", "VIN", "/RP2040/DVDD", "HDMI_+5V", "/Debugger/USB.VBUS", "-5V"):
            self.assertTrue(is_supply(n), n)
        for n in ("VBUS_EN", "1V8_FB", "/SoM_IO/I2C0_SCL_1V8", "/Peripherals/FAN_PWM_5V", "DDR4_ZQ0"):
            self.assertFalse(is_supply(n), n)

    def test_pullup_to_p3v3_counts(self):
        comps = [("U1", "MCU", "fp"), ("U2", "EEPROM", "fp"), ("R1", "4K7", "fp"), ("R2", "4K7", "fp")]
        nets = [("P3V3", ["R1.2", "R2.2"]), ("/I2C.SCL", ["U1.1", "U2.1", "R1.1"]),
                ("/I2C.SDA", ["U1.2", "U2.2", "R2.1"])]
        self.assertFalse([i for i in check(comps, nets) if i["rule"] == "i2c_pullup"])

    def test_off_board_prefix_is_exact(self):
        self.assertEqual(check([("PS1", "module", "fp")], [("EN", ["PS1.1"])]),
                         [{"rule": "floating", "ref": "PS1", "severity": "medium"}])

    def test_no_duplicate_findings(self):
        out = check([("U1", "MCU", "fp")], [("EN", ["U1.1"]), ("BOOT0", ["U1.2"])])
        self.assertEqual(out, [{"rule": "floating", "ref": "U1", "severity": "medium"}])

    def test_zero_ohm_is_not_a_series_resistor(self):
        comps = [("D1", "LED", "fp"), ("R1", "0R", "fp")]
        nets = [("+3V3", ["R1.1"]), ("N1", ["R1.2", "D1.1"]), ("GND", ["D1.2"])]
        self.assertEqual([i["rule"] for i in check(comps, nets)], ["led_resistor"])

    def test_three_pin_jumper_does_not_merge_rails(self):
        comps = [("D1", "LED", "fp"), ("JP1", "Jumper_3", "fp"), ("R9", "10k", "fp")]
        nets = [("+3V3", ["D1.1", "JP1.1"]), ("GND", ["D1.2", "JP1.3", "R9.1"]), ("A", ["JP1.2", "R9.2"])]
        self.assertIn("led_resistor", [i["rule"] for i in check(comps, nets)])

    def test_bad_ai_output_is_sanitised(self):
        junk = [{"rule": "floating", "ref": "U5", "severity": None},
                {"rule": "floating", "ref": "U5", "severity": "high"},
                {"rule": "x", "ref": None}, {"rule": "y", "ref": ["a"]}, "nonsense"]
        comps, nets = parse_text(open(os.path.join(ROOT, "examples/sample_netlist.txt")).read())
        with mock.patch.object(review, "ask_model", return_value=junk):
            issues, _ = review.review_netlist(comps, nets)
        ai = [i for i in issues if i["source"] == "ai"]
        self.assertEqual(ai, [{"rule": "floating", "ref": "U5", "severity": "medium", "source": "ai"}])
        review.format_report(issues)  # must not raise

    def test_exit_codes(self):
        ex = os.path.join(ROOT, "examples/esp32_sensor_board.xml")
        with mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            self.assertEqual(review.main([ex, "--rules-only"]), 1)
            self.assertEqual(review.main([ex, "--rules-only", "--fail-on", "high"]), 1)
            self.assertEqual(review.main(["/nonexistent.xml", "--rules-only"]), 2)
        clean = _tmp("COMPONENTS:\nU1 MCU fp=x\nNETS:\nGPIO1: U1.5\n", ".txt")
        with mock.patch("sys.stdout"):
            self.assertEqual(review.main([clean, "--rules-only"]), 0)


if __name__ == "__main__":
    unittest.main()
