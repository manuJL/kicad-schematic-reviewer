"""Integration + end-to-end tests: run the real CLI, the KiCad hooks, the PCM package and the
Ollama client against real processes and files. Tests that need KiCad (kicad-cli / pcbnew) or the
pic_programmer demo copy are skipped automatically when those aren't installed.

Run everything: python -m unittest discover -s tests -v
"""
import http.server
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
EXAMPLE = os.path.join(ROOT, "examples", "esp32_sensor_board.xml")
# a copy of KiCad's pic_programmer demo; set KICAD_DEMO_DIR to point at yours
DEMO = os.environ.get("KICAD_DEMO_DIR") or os.path.expanduser("~/Documents/KiCad_Project/kicad_plugin_test/pic_programmer")
KICAD_CLI = shutil.which("kicad-cli")
try:
    import pcbnew  # noqa: F401
    HAVE_PCBNEW = True
except Exception:  # noqa: BLE001
    HAVE_PCBNEW = False


def cli(*args, env=None):
    e = {**os.environ, "PYTHONPATH": ROOT, "OLLAMA_URL": "http://127.0.0.1:1/x", **(env or {})}
    return subprocess.run([sys.executable, "-m", "reviewer.review", *args], capture_output=True,
                          text=True, cwd=ROOT, env=e, timeout=300)


class TestCLI(unittest.TestCase):
    def test_text_report_and_exit_code(self):
        r = cli(EXAMPLE)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("AI model unavailable", r.stdout)                 # graceful offline fallback
        for line in ("decoupling    +3V3", "floating      U1", "footprint     U3",
                     "i2c_pullup    /I2C_SCL", "led_resistor  D1"):
            self.assertIn(line, r.stdout)

    def test_json_output_is_valid(self):
        r = cli(EXAMPLE, "--rules-only", "--json")
        data = json.loads(r.stdout)
        self.assertEqual(len(data["issues"]), 5)
        self.assertTrue(all(i["source"] == "rules" for i in data["issues"]))

    def test_fail_on_threshold(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
        tmp.write("COMPONENTS:\nU1 MCU fp=x\nU2 IC fp=\nNETS:\nGPIO: U1.1 U2.1\n")   # only a medium finding
        tmp.close()
        self.assertEqual(cli(tmp.name, "--rules-only", "--fail-on", "high").returncode, 0)
        self.assertEqual(cli(tmp.name, "--rules-only", "--fail-on", "medium").returncode, 1)

    def test_errors_exit_2(self):
        self.assertEqual(cli("/nonexistent.xml", "--rules-only").returncode, 2)
        bad = tempfile.NamedTemporaryFile("w", suffix=".net", delete=False)
        bad.write('(export (version "E"))'); bad.close()
        r = cli(bad.name, "--rules-only")
        self.assertEqual(r.returncode, 2)
        self.assertIn("kicadxml", r.stderr)                              # tells the user how to fix it


class TestKiCadHooks(unittest.TestCase):
    def test_bom_hook_end_to_end(self):
        out_dir = tempfile.mkdtemp()
        r = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "kicad_plugin", "bom_hook.py"), EXAMPLE,
                            os.path.join(out_dir, "sub", "board")], capture_output=True, text=True,
                           env={**os.environ, "OLLAMA_URL": "http://127.0.0.1:1/x"}, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("led_resistor", r.stdout)
        saved = os.path.join(out_dir, "sub", "board_review.txt")
        self.assertTrue(os.path.exists(saved))                           # creates missing folders
        with open(saved) as f:
            self.assertIn("decoupling", f.read())

    def test_bom_hook_errors_are_messages_not_tracebacks(self):
        hook = os.path.join(ROOT, "kicad_plugin", "bom_hook.py")
        bad = os.path.join(tempfile.mkdtemp(), "bad.xml")
        with open(bad, "w") as f:
            f.write("<export><broken")
        for args in ([], [bad, bad]):
            r = subprocess.run([sys.executable, "-I", hook, *args], capture_output=True, text=True, timeout=60)
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn("Traceback", r.stderr)

    def test_pcm_package_builds_and_runs_from_zip(self):
        build_dir = tempfile.mkdtemp()                                   # not the release in dist/
        r = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "scripts", "build_pcm.py"), build_dir],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        zpath = r.stdout.split("Built ", 1)[1].splitlines()[0].strip()
        names = set(zipfile.ZipFile(zpath).namelist())
        for need in ("metadata.json", "plugins/__init__.py", "plugins/icon.png", "resources/icon.png",
                     "plugins/bom_hook.py", "plugins/reviewer/rules.py", "plugins/reviewer/review.py"):
            self.assertIn(need, names)
        meta = json.loads(zipfile.ZipFile(zpath).read("metadata.json"))
        self.assertEqual(meta["identifier"], "com.github.manujl.kicad-schematic-reviewer")
        schema = "/usr/share/kicad/schemas/pcm.v1.schema.json"
        try:
            import jsonschema
        except ImportError:
            jsonschema = None
        if jsonschema and os.path.exists(schema):
            with open(schema) as f:
                jsonschema.validate(meta, json.load(f))
        # run the packaged copy of the reviewer (not the repo copy)
        unz = tempfile.mkdtemp()
        zipfile.ZipFile(zpath).extractall(unz)
        r = subprocess.run([sys.executable, "-I", "-c",
                            "import sys; sys.path.insert(0, 'plugins'); "
                            "from reviewer.review import review_path, format_report; "
                            f"print(format_report(*review_path({EXAMPLE!r}, use_llm=False)))"],
                           capture_output=True, text=True, cwd=unz, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("i2c_pullup", r.stdout)

    @unittest.skipUnless(HAVE_PCBNEW, "needs KiCad's pcbnew Python module")
    def test_pcbnew_plugin_module_loads(self):
        path = os.path.join(ROOT, "kicad_plugin", "plugins", "__init__.py")
        spec = importlib.util.spec_from_file_location("ksr_plugin", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["ksr_plugin"] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception:  # noqa: BLE001  register() needs the KiCad GUI; the class must still exist
            pass
        self.assertTrue(hasattr(mod, "SchematicReviewer"))
        plugin = mod.SchematicReviewer()
        plugin.defaults()
        self.assertEqual(plugin.name, "AI Schematic Review")
        self.assertTrue(os.path.exists(plugin.icon_file_name))


@unittest.skipUnless(KICAD_CLI and os.path.isdir(DEMO), "needs kicad-cli and the pic_programmer demo copy")
class TestRealKiCadProject(unittest.TestCase):
    def test_review_kicad_sch_via_kicad_cli(self):
        """Same board as the KiCad 10 GUI test (docs/kicad_plugin_result.png): 2 decoupling findings."""
        r = cli(os.path.join(DEMO, "pic_programmer.kicad_sch"), "--json")
        data = json.loads(r.stdout)
        found = {(i["rule"], i["ref"]) for i in data["issues"] if i["source"] == "rules"}
        self.assertEqual(found, {("decoupling", "VCC"), ("decoupling", "/pic_sockets/VCC_PIC")})
        self.assertTrue(any("too large for the AI model" in n or "unavailable" in n for n in data["notes"]))


class _FakeOllama(http.server.BaseHTTPRequestHandler):
    reply = {}

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = json.dumps({"message": {"content": json.dumps(self.reply)}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class TestOllamaIntegration(unittest.TestCase):
    """The real HTTP client talking to a fake Ollama server that returns messy model output."""

    def setUp(self):
        _FakeOllama.reply = {"issues": [
            {"rule": "floating", "ref": "U1", "severity": "high"},      # duplicate of a rules finding
            {"rule": "led_resistor", "ref": "D1", "severity": None},    # duplicate, bad severity
            {"rule": "decoupling", "ref": "NOT_ON_BOARD"},              # invented ref -> dropped
            {"rule": "made_up_rule", "ref": "U1"},                      # unknown rule -> dropped
            {"rule": "footprint", "ref": "C1"}]}                        # real part, new -> kept as low/ai
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), _FakeOllama)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}/api/chat"

    def tearDown(self):
        self.srv.shutdown()

    def test_ai_findings_are_validated(self):
        r = cli(EXAMPLE, "--json", env={"OLLAMA_URL": self.url})
        data = json.loads(r.stdout)
        ai = [i for i in data["issues"] if i["source"] == "ai"]
        self.assertEqual(ai, [{"rule": "footprint", "ref": "C1", "severity": "low", "source": "ai"}])
        self.assertEqual(data["notes"], [])


if __name__ == "__main__":
    unittest.main()
