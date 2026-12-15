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
        with open(os.path.join(ROOT, "data/test.jsonl")) as f:
            row = json.loads(f.readline())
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
        with open(os.path.join(ROOT, "examples/esp32_sensor_board.xml"), encoding="utf-8") as f:
            xml = f.read()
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

    def test_led_string_is_low(self):
        comps = [("D1", "LED", "fp"), ("D2", "LED", "fp"), ("U1", "LED_driver", "fp")]
        nets = [("A", ["U1.1", "D1.2"]), ("B", ["D1.1", "D2.2"]), ("GND", ["D2.1", "U1.2"])]
        sev = {i["ref"]: i["severity"] for i in check(comps, nets) if i["rule"] == "led_resistor"}
        self.assertEqual(sev, {"D1": "low", "D2": "low"})

    def test_led_detected_by_footprint(self):
        xml = ('<export version="E"><components><comp ref="D3"><value>Yellow</value>'
               '<footprint>LED_SMD:LED_0603_1608Metric</footprint><libsource lib="x" part="LED_Small"/></comp>'
               '<comp ref="R18"><value>0R</value><footprint>Resistor_SMD:R_0402</footprint></comp></components>'
               '<nets><net name="+1V8"><node ref="R18" pin="1"/></net><net name="N"><node ref="D3" pin="2"/>'
               '<node ref="R18" pin="2"/></net><net name="GND"><node ref="D3" pin="1"/></net></nets></export>')
        comps, nets, meta = load(_tmp(xml, ".xml"))
        self.assertEqual(check(comps, nets, meta),
                         [{"rule": "led_resistor", "ref": "D3", "severity": "high"}])

    def test_module_not_counted_as_ic(self):
        comps = [("U1", "RaspberryPi_Pico", "MCU_RaspberryPi:RPi_Pico_SMD"), ("U2", "ESP32-WROOM-32", "fp")]
        nets = [("VCC", ["U1.39", "U2.2"]), ("GND", ["U1.3", "U2.1"])]
        self.assertEqual([(i["rule"], i["ref"]) for i in check(comps, nets)], [("decoupling", "VCC")])
        comps2 = [comps[0], ("C1", "100n", "fp"), comps[1]]
        nets2 = [("VCC", ["U1.39", "U2.2", "C1.1"]), ("GND", ["U1.3", "U2.1", "C1.2"])]
        self.assertEqual(check(comps2, nets2), [])  # Pico ignored, 1 cap for the WROOM

    def test_malformed_and_binary_input(self):
        with self.assertRaises(NetlistFormatError):
            load(_tmp("<export><components>", ".xml"))
        with self.assertRaises(NetlistFormatError):
            load(_tmp("\x00\x01binary", ".bin"))

    def test_en_inside_signal_name_is_not_critical(self):
        self.assertEqual(check([("U1", "MCU", "fp")], [("/UART_TX_EN", ["U1.4"])]), [])
        self.assertEqual(len(check([("U1", "MCU", "fp")], [("unconnected-(U1-CHIP_PU-Pad3)", ["U1.3"])])), 1)

    def test_bad_ai_output_is_sanitised(self):
        junk = [{"rule": "floating", "ref": "U1", "severity": None},
                {"rule": "floating", "ref": "U1", "severity": "high"},     # duplicate
                {"rule": "decoupling", "ref": "IC"},                        # ref not on the board
                {"rule": "made_up", "ref": "U1"},                           # unknown rule
                {"rule": "x", "ref": None}, {"rule": "y", "ref": ["a"]}, "nonsense"]
        with open(os.path.join(ROOT, "examples/sample_netlist.txt")) as f:
            comps, nets = parse_text(f.read())
        with mock.patch.object(review, "ask_model", return_value=junk):
            issues, _ = review.review_netlist(comps, nets)
        ai = [i for i in issues if i["source"] == "ai"]
        self.assertEqual(ai, [{"rule": "floating", "ref": "U1", "severity": "low", "source": "ai"}])
        self.assertIn("unverified", review.format_report(ai))
        review.format_report(issues)  # must not raise

    def test_led_on_supply_rail_needs_its_own_resistor(self):
        """An I2C pull-up on +5V is not the series resistor of an LED hanging off +5V."""
        comps = [("D1", "LED", "fp"), ("U1", "MCU", "fp"), ("R1", "4k7", "fp"), ("C1", "100n", "fp")]
        nets = [("+5V", ["D1.2", "R1.1", "U1.1", "C1.1"]), ("/LED", ["D1.1", "U1.7"]),
                ("/SDA", ["R1.2", "U1.5"]), ("GND", ["U1.2", "C1.2"])]
        led = [i for i in check(comps, nets) if i["rule"] == "led_resistor"]
        self.assertEqual([(i["ref"], i["severity"]) for i in led], [("D1", "high")])
        comps.append(("R2", "330", "fp"))                              # with a series resistor: clean
        nets = [(n, p if n != "/LED" else ["D1.1", "R2.1"]) for n, p in nets] + [("/LED_DRV", ["R2.2", "U1.7"])]
        self.assertEqual([i for i in check(comps, nets) if i["rule"] == "led_resistor"], [])

    def test_token_estimate_counts_digits(self):
        with open(os.path.join(ROOT, "examples/esp32_sensor_board.xml")) as f:
            comps, nets, _ = load(os.path.join(ROOT, "examples/esp32_sensor_board.xml"))
        text = to_text(comps, nets)
        self.assertGreater(review.estimate_tokens(text), len(text) / 2)   # netlists: < 2 chars per token
        self.assertEqual(review.estimate_tokens("R12 10k"), 6)              # R12, 1, 0, k -> R 1 2 1 0 k

    def test_model_output_errors_are_not_reported_as_offline(self):
        from reviewer.llm import ModelOutputError, parse_issues
        self.assertEqual(parse_issues('{"issues": null}'), [])
        self.assertEqual(parse_issues('x {"issues": [{"rule": "footprint", "ref": "C1"}]} {"other": 1}'),
                         [{"rule": "footprint", "ref": "C1"}])
        for bad in ('{"issues": [1,]}', "no json here", '{"issues": "none"}'):
            with self.assertRaises(ModelOutputError):
                parse_issues(bad)
        with open(os.path.join(ROOT, "examples/sample_netlist.txt")) as f:
            comps, nets = parse_text(f.read())
        with mock.patch.object(review, "ask_model", side_effect=ModelOutputError("invalid JSON")):
            _, notes = review.review_netlist(comps, nets)
        self.assertTrue(any("not valid JSON" in n for n in notes))
        self.assertFalse(any("unavailable" in n for n in notes))

    def test_empty_netlist_is_an_error(self):
        empty = _tmp('<?xml version="1.0"?><export version="E"><components/><nets/></export>', ".xml")
        with mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            self.assertEqual(review.main([empty, "--rules-only"]), 2)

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
