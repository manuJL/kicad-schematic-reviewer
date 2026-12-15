# KiCad Schematic Reviewer

**Catch common schematic mistakes before you order the PCB**, using a deterministic rule engine plus a small fine-tuned LLM that runs **fully offline**.

[![Model on Hugging Face](https://img.shields.io/badge/%F0%9F%A4%97%20Model-1Manu%2Fkicad--reviewer--qwen2.5--3b-yellow)](https://huggingface.co/1Manu/kicad-reviewer-qwen2.5-3b)
![Python](https://img.shields.io/badge/python-3.8%2B-blue)
![KiCad](https://img.shields.io/badge/KiCad-8%20%7C%209%20%7C%2010-314cb6)
![Tests](https://img.shields.io/badge/tests-29%20passing-brightgreen)
![License](https://img.shields.io/badge/code-MIT-green)

```text
$ python -m reviewer.review examples/esp32_sensor_board.xml
[HIGH  ] decoupling    +3V3           (rules) - add a 100 nF capacitor to GND close to each IC supply pin
[MEDIUM] floating      U1             (rules) - tie this RESET/EN/BOOT pin to a defined level (e.g. 10k pull-up)
[MEDIUM] footprint     U3             (rules) - assign a footprint before generating the PCB
[HIGH  ] i2c_pullup    /I2C_SCL       (rules) - add a pull-up resistor (2.2k-10k) from this line to the supply
[HIGH  ] led_resistor  D1             (rules) - add a series resistor to limit the LED current
```

![AI Schematic Review running in the KiCad 10 PCB Editor](docs/kicad_plugin_result.png)
*The plugin running in the KiCad 10.0.8 PCB Editor on KiCad's `pic_programmer` demo: two rails share too few decoupling capacitors.*

## What it checks
| Rule | Finds |
|---|---|
| `decoupling` | A supply rail with fewer capacitors to GND than ICs |
| `i2c_pullup` | SDA/SCL lines with no pull-up resistor to the supply |
| `led_resistor` | LEDs with no series current-limiting resistor |
| `footprint` | Components with no footprint assigned |
| `floating` | RESET / EN / BOOT pins connected to nothing |

KiCad's built-in ERC focuses on electrical pin conflicts. These are the "forgot a passive" mistakes beginners (and tired engineers) make, which ERC usually doesn't flag.

**Severity levels**
| Severity | Meaning |
|---|---|
| `high` | Almost certainly a mistake: fix before ordering |
| `medium` | Likely a mistake (missing footprint, floating reset/enable pin) |
| `low` | May be fine, please verify: I2C bus that leaves the board, LED string or current-sink drive, simulation-only schematic, any **AI suggestion** |

## How it works
```
.kicad_sch ──kicad-cli──► XML netlist ──convert.py──► compact COMPONENTS/NETS text
                                                     │
                              ┌──────────────────────┴──────────────────────┐
                              ▼                                             ▼
                     rules.py (deterministic)                 llm.py → Ollama → fine-tuned
                     instant, exact, always on                Qwen2.5-3B (optional, offline)
                              └──────────────► merge + report ◄─────────────┘
                                         (CLI · Schematic Editor · PCB toolbar)
```
- **Rules are authoritative.** They are exact graph checks, need no GPU, and work even when no model is installed.
  - They read KiCad's **pin types**: a rail is a net that feeds `power_in` pins, and an IC counts toward a rail only through its power pins.
  - Nets bridged by **0 Ω resistors or 2-pin jumpers** are followed, but a 0 Ω part never counts as a pull-up or series resistor.
  - **Simulation sources, DNP and "exclude from board" parts** are skipped, and intentional **no-connect flags** are respected.
  - Findings that may be fine get **`low`** severity with a hint. Examples: an I2C bus that leaves the board through a connector (the pull-ups may be on the other side), or an LED string or LED driven by a current-sink pin.
  - LEDs, resistors and connectors are recognised from the KiCad **symbol library and footprint**, not only the reference letter. Dev-board modules (Pico, XIAO, SuperMini) and ESD arrays aren't counted as chips needing decoupling, and SPICE testbenches are recognised.
- **The model is an optional, extensible layer.** It was trained end to end on the same task, and future versions add checks that are hard to express as rules (component values, datasheet requirements, explanations).
  - It's only called when the board fits its training context (about 1,100 tokens, counted the way Qwen splits netlist text: every digit is its own token).
  - Its findings are kept only if they name a known rule and a part or net that exists on the board.
  - They are shown as **`low`, "AI suggestion (unverified)"**, because the v1 model doesn't yet generalise to real boards (see [below](#the-ai-model-on-real-boards)).

## Results
Held-out test set: 300 synthetic boards (`data/test.jsonl`), generated with a different seed from the training data.

| Reviewer | Valid JSON | Exact match |
|---|---|---|
| Qwen2.5-3B-Instruct, base, zero-shot (n=100) | 94% | 7% |
| **Fine-tuned model v1** (LoRA, n=300) | **100%** | **88.3%** |
| Rule engine (`scripts/eval_rules.py`)\* | n/a | **100%** (precision and recall 100% on every rule) |

\* Decoupling is scored per board (detected or not), because of the finding below.

### Finding: the model's remaining error was label ambiguity, not model error
In the v1 data generator every IC and every decoupling capacitor shares the same supply rail. So when one IC's capacitor is removed, **the netlist doesn't say which IC it was.**
63 of the 85 decoupling test cases are like this. Guessing among 2–4 ICs predicts about 13% error, close to the model's 11.7%.

**Fix (v2):** `training/train_kicad_v2.py` labels decoupling **per rail** (`"ref": "+3V3"`). That is the only thing a netlist can actually show, since which capacitor serves which IC is a PCB-placement question.
Checked on 5,000 freshly generated boards, the v2 labels agree with the rule engine **100%**, so every label can be learned. Retraining v2 is on the roadmap.

## Real boards
Synthetic tests aren't enough, so the rules were checked on **67 real KiCad boards**:
- **35 official KiCad demo projects** ([gitlab.com/kicad/code/kicad › demos](https://gitlab.com/kicad/code/kicad/-/tree/master/demos)), from 1 to 1,507 parts, including an NVIDIA Jetson baseboard, a Raspberry Pi CM5 carrier and a VME board
- **32 boards from 12 open-hardware projects** (not listed, so they can stay a fair test set)

```bash
python scripts/eval_real.py /path/to/kicad/projects --details
```
Every high/medium finding was **checked by hand** against the netlist. Tuning removed whole classes of false alarms:
- SPI `SCLK` read as I2C `SCL`
- rails named `P3V3` or `VIN` not recognised
- pull-ups behind 0 Ω links
- dev-board modules (Pico, SuperMini) and ESD arrays counted as chips
- isolated grounds (`/GND_1+2`)
- intentional no-connect flags flagged as floating pins
- SPICE testbenches treated as boards

| | Before tuning | **After tuning (same 67 boards)** |
|---|---|---|
| High/medium findings on the 67 boards | 74 | **15** |
| …useful (real problem or reasonable check) | 14 (19%) | **14 (93%)** |

The 15 findings now are 14 × `decoupling` and 1 × `led_resistor`. They include:
- EEPROMs with no capacitor (rp2040-dmxsun I/O boards)
- a buffer with no capacitor (Sofle keyboard)
- a power mux input with no capacitor (One-Air-Max)
- an LED fed through a 0 Ω link (TinyTapeout demo)

The one false alarm is a battery-holder rail whose capacitor returns to `BAT-` instead of ground.

> ⚠️ **Honest caveat: the 93% is an in-sample number.** These 67 boards were also the boards the rules were tuned on.
> In December 2026 an independent hand audit checked the rule engine on a **different** sample: 107 unseen KiCad projects, mostly hobby boards.
> There, only **about 40% of the natural high/medium findings were correct**. The main causes:
> - dev-board modules and breakouts (nice!nano, Teensy, XIAO, sensor breakouts) treated as bare chips
> - rail names such as `D+3V3` or `V_SYS` not recognised
> - signal nets such as `LCD_RST` treated as a chip's reset pin
> - test, demo, simulation and library folders counted as real boards
>
> Fixes for all of these are in development and will ship in the next release, together with a fresh precision number measured on unseen boards.
> Until then, treat the findings as a **checklist to verify**, not as verdicts.

**Deliberately broken boards are caught.** In a separate test the verifier removed decoupling caps, I2C pull-ups and LED resistors, blanked footprints and left reset pins floating; each was detected.
**Fuzzing** (empty, malformed, binary, unicode or huge netlists, plus 200 random mutations of real boards) produces no crashes, only clear format errors.

The model is skipped on boards larger than its training context.

> ⚠️ **Correction (Dec 2026):** up to v0.2.0 the size check estimated tokens as characters ÷ 3.5. Netlists are dense (every digit is a separate token), so real counts are more than 2× higher. Many boards that were sent to the model, including most of the 21 demos below, were therefore larger than anything it was trained on. The size check now counts tokens properly; the results below are kept as measured.

## The AI model on real boards
The v1 model was trained only on synthetic netlists, so it was also run on **21 KiCad demo boards** (the ones the old, too-low size estimate let through):

| | Result |
|---|---|
| Valid JSON | **21 / 21** |
| Clean boards correctly reported clean | 2 / 2 |
| Missing-footprint findings | 19 correct, but incomplete: it names 1–2 parts when 3–39 lack footprints |
| Decoupling / I2C findings | **0 of 7 correct**: op-amps in SPICE testbenches, a voltage source, a part that doesn't exist, an antenna net |
| Real problem found by the rules | Missed (sonde xilinx decoupling) |

**Conclusion:** the model learned the synthetic distribution, not real-board judgement. That's why the rule engine is authoritative and AI output is labelled as unverified.
The next model version will be trained on real boards labelled by the rule engine.

## Quick start
No dependencies: standard-library Python only, so it also runs inside KiCad's bundled Python.
```bash
git clone https://github.com/manuJL/kicad-schematic-reviewer
cd kicad-schematic-reviewer

python -m reviewer.review my_board.kicad_sch          # needs KiCad 7+ (kicad-cli)
python -m reviewer.review netlist.xml                 # KiCad XML netlist
python -m reviewer.review netlist.txt --rules-only    # compact text, no AI
python -m reviewer.review my_board.kicad_sch --json   # machine-readable output
```
Exit codes: `0` = clean, `1` = issues at or above `--fail-on` (default `low`), `2` = error. That makes it usable in CI or pre-commit, e.g. `--fail-on high`.
Only **XML** netlists are accepted. KiCad's default s-expression `.net` is rejected with a clear message instead of being misread as an empty board.

### Command-line reference
| Option | Effect |
|---|---|
| `path` | `.kicad_sch` (exported with kicad-cli), KiCad XML netlist, or compact `.txt` netlist |
| `--rules-only` | Don't call the AI model |
| `--json` | Print JSON instead of the text report |
| `--fail-on low\|medium\|high` | Lowest severity that makes the exit code `1` (default `low`) |

| Environment variable | Default |
|---|---|
| `OLLAMA_URL` | `http://localhost:11434/api/chat` |
| `KICAD_REVIEWER_MODEL` | `kicad-reviewer` |

JSON output (`--json`):
```json
{
  "issues": [
    {"rule": "decoupling", "ref": "+3V3", "severity": "high", "source": "rules"},
    {"rule": "floating", "ref": "U1", "severity": "medium", "source": "rules"}
  ],
  "notes": []
}
```
`source` is `rules` or `ai`. `notes` explains when the model was skipped (offline, or board too large).

### Optional: enable the AI model (offline, about 1.9 GB)
```bash
# install Ollama: https://ollama.com
pip install -U huggingface_hub
hf download 1Manu/kicad-reviewer-qwen2.5-3b --local-dir kr --include "*.gguf" --include "Modelfile"
cd kr && ollama create kicad-reviewer -f Modelfile
```
Without the model the reviewer prints a note and runs rules only.

## Use it inside KiCad
> **Tested in KiCad 10.0.8:** installed with the Plugin and Content Manager, and the PCB Editor toolbar button reviewed a real project (screenshot above).
> Not yet tested by hand: KiCad 8/9, Windows/macOS, and the Schematic Editor hook. Please open an issue if something breaks.

### Option A: Schematic Editor (KiCad 7, 8, 9, 10)
1. Schematic Editor → **Tools → Generate Legacy Bill of Materials** (older versions: *Generate BOM*) → **+**
2. Command line:
   ```
   python3 "/path/to/kicad-schematic-reviewer/kicad_plugin/bom_hook.py" "%I" "%O"
   ```
3. Click **Generate**. The review appears in the dialog and is saved as `<project>_review.txt`.

### Option B: PCB Editor toolbar button (recommended)
Selects the affected footprints on the board.
Easiest: download `kicad-schematic-reviewer-0.2.0-pcm.zip` from the [latest release](https://github.com/manuJL/kicad-schematic-reviewer/releases/latest). Or build it yourself:
```bash
python scripts/build_pcm.py        # → dist/kicad-schematic-reviewer-0.2.0-pcm.zip
```
KiCad → **Plugin and Content Manager → Install from File…** → choose the zip → PCB Editor → **Tools → External Plugins → Refresh Plugins**.
This uses the `pcbnew` ActionPlugin (SWIG) API. It works in **KiCad 8, 9 and 10** (checked against the KiCad 10.0.8 Python API). KiCad 11 removes this API in favour of the new IPC API, so the package is marked for KiCad < 11, and an IPC port is planned.

## Troubleshooting
| Message | Fix |
|---|---|
| `kicad-cli not found` | Install KiCad 7+. On Windows/macOS, `kicad-cli` sits next to the KiCad executable; add it to `PATH`, or pass an exported XML netlist instead |
| `… is a KiCad s-expression netlist` | Export XML: `kicad-cli sch export netlist --format kicadxml -o netlist.xml board.kicad_sch` |
| `AI model unavailable … Rules only.` | Start Ollama (`ollama serve`) and create the model (see above), or ignore it: rules still run |
| `Board too large for the AI model` | Expected for big boards; the rules review the whole board |
| `kicad-cli netlist export failed (exit 3)` | The schematic couldn't be loaded. Open and save it once in your KiCad version |
| Toolbar button missing in the PCB Editor | **Tools → External Plugins → Refresh Plugins**; KiCad 8–10 only |

## Development
```bash
python -m unittest discover -s tests                 # 29 tests: unit + integration + end-to-end
python scripts/eval_rules.py                         # synthetic test set (300 boards)
python scripts/eval_real.py /path/to/projects        # any folder of KiCad projects
python scripts/build_pcm.py                          # plugin package for KiCad's PCM
```
Standard library only: please keep it that way, since the plugin runs inside KiCad's bundled Python.

## Changelog
- **Unreleased (main):**
  - Token estimate fixed (it was more than 2× too low, so oversized boards reached the model)
  - `led_resistor`: an LED hanging off a supply rail is no longer "limited" by an unrelated resistor on that rail (e.g. an I2C pull-up)
  - An invalid model answer is reported as such, not as "Ollama not running"
  - An empty netlist or failed export is an error (exit 2), not "No issues found"
  - kicad-cli gets a 5-minute timeout and an absolute path; no temp folders left behind; `.KICAD_SCH` accepted
- **In progress (Dec 2026):**
  - Independent held-out audit of the rule engine (about 40% precision on unseen hobby boards, see "Real boards"). Fixes: module/breakout detection, wider rail detection, reset pins matched by pin name, addressable LEDs, skipping non-board folders.
  - A training dataset built from real KiCad boards for the next model.
- **0.2.0** (2026-12):
  - Rules tuned and hand-verified on 67 real KiCad boards (93% of high/medium findings useful, up from 19%)
  - Pin-type rail detection, connector/LED/resistor detection from libraries and footprints, `low` severity
  - 13 code-review fixes; s-expression netlists rejected instead of reported clean; `--fail-on`, exit codes 0/1/2
  - AI findings validated against the board and labelled unverified; package for KiCad 8–10; 20 tests
- **0.1.0** (2026-12): first release: rule engine, Ollama client, CLI, Schematic Editor hook, PCB toolbar plugin, v2 training labels

## Repository layout
```
reviewer/          convert.py (KiCad XML/text → netlist), rules.py, llm.py (Ollama), review.py (merge + CLI)
kicad_plugin/      bom_hook.py (Schematic Editor), plugins/__init__.py (PCB toolbar), metadata.json, icons
training/          train_kicad_free.py (v1, the published model), train_kicad_v2.py (per-rail decoupling labels)
scripts/           eval_rules.py (synthetic test set), eval_real.py (real KiCad projects), build_pcm.py
examples/          esp32_sensor_board.xml (KiCad XML with 5 planted bugs), sample_netlist.txt
data/              test.jsonl (300 held-out boards), base/finetuned scores
tests/             29 tests: python -m unittest discover -s tests
                   test_reviewer.py (unit) · test_integration.py (CLI, KiCad hooks, PCM zip, pcbnew plugin,
                   real kicad-cli export, Ollama client against a fake server)
```

## Training (v1)
QLoRA on `unsloth/Qwen2.5-3B-Instruct-bnb-4bit` with r=32 on all attention and MLP projections (about 59.9 M trainable params).
The data was 60k synthetic netlists with injected bugs plus 10.6k public netlist examples.
It ran for 2 epochs with max length 1,536, entirely on the **free Colab T4**, with resumable "marathon" training (checkpoints to Drive, a time guard before the 12 h limit). The output is a LoRA adapter plus a Q4_K_M GGUF.
Details: [model card](https://huggingface.co/1Manu/kicad-reviewer-qwen2.5-3b).

## Limitations
- The **rules** reach 93% useful findings on their 67-board tuning set but about 40% on an unseen sample of hobby boards (fixes in progress). The **model** has only been trained on synthetic netlists.
- The model's 1,536-token context is too small for most real schematics (the rules have no limit).
- Some heuristics still depend on names and reference prefixes: `SDA/SCL`, `RESET/EN/BOOT`, `U/IC`, `R`, `C`, `D/LED`. Supply detection uses pin types when available.
- `decoupling` counts capacitors per rail: it notices when a rail has fewer caps than ICs, not which IC lacks one, and it can't check placement or values. Removing most (but not all) caps from a well-decoupled rail goes unnoticed.
- Five rules only. This is a pre-flight checklist, not a replacement for ERC/DRC or a human review.

## Roadmap
- [x] Fine-tuned model + GGUF on Hugging Face
- [x] Rule engine, KiCad XML converter, CLI, tests
- [x] Schematic Editor hook, PCB toolbar plugin, PCM package
- [x] v2 labels (per-rail decoupling)
- [x] Rules tuned and hand-verified on 67 real KiCad boards (93% useful, in-sample)
- [x] Independent audit on unseen boards (about 40% before fixes)
- [ ] Ship the rule fixes and publish held-out precision
- [ ] Retrain the model on real KiCad boards (dataset in progress)
- [ ] More checks (USB-C, crystals, regulators, protection)
- [ ] KiCad IPC API plugin (KiCad 11)

## License
Code: MIT (see `LICENSE`). The model weights on Hugging Face are derived from Qwen2.5-3B-Instruct and follow the Qwen Research License.

Made by [manuJL](https://github.com/manuJL) · model on Hugging Face: [1Manu](https://huggingface.co/1Manu)
