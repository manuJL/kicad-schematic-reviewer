import json
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)
from reviewer.convert import load, parse_text, to_text  # noqa: E402
from reviewer.rules import check  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
