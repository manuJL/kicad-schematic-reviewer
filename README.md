# KiCad Schematic Reviewer

**Catch common schematic mistakes before you order the PCB**, using a deterministic rule engine plus a small fine-tuned LLM that runs **fully offline**.

[![Model on Hugging Face](https://img.shields.io/badge/%F0%9F%A4%97%20Model-1Manu%2Fkicad--reviewer--qwen2.5--3b-yellow)](https://huggingface.co/1Manu/kicad-reviewer-qwen2.5-3b)
![Python](https://img.shields.io/badge/python-3.8%2B-blue)
![KiCad](https://img.shields.io/badge/KiCad-8%20%7C%209%20%7C%2010-314cb6)
![Tests](https://img.shields.io/badge/tests-20%20passing-brightgreen)
![License](https://img.shields.io/badge/code-MIT-green)

```text
$ python -m reviewer.review examples/esp32_sensor_board.xml
[HIGH  ] decoupling    +3V3           (rules) - add a 100 nF capacitor to GND close to each IC supply pin
[MEDIUM] floating      U1             (rules) - tie this RESET/EN/BOOT pin to a defined level (e.g. 10k pull-up)
[MEDIUM] footprint     U3             (rules) - assign a footprint before generating the PCB
[HIGH  ] i2c_pullup    /I2C_SCL       (rules) - add a pull-up resistor (2.2k-10k) from this line to the supply
[HIGH  ] led_resistor  D1             (rules) - add a series resistor to limit the LED current
```

## What it checks
| Rule | Finds |
|---|---|
| `decoupling` | A supply rail with fewer capacitors to GND than ICs |
| `i2c_pullup` | SDA/SCL lines with no pull-up resistor to the supply |
| `led_resistor` | LEDs with no series current-limiting resistor |
| `footprint` | Components with no footprint assigned |
| `floating` | RESET / EN / BOOT pins connected to nothing |

KiCad's built-in ERC focuses on electrical pin conflicts. These are the "forgot a passive" mistakes beginners (and tired engineers) make, which ERC usually doesn't flag.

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
- **The model is the extensible layer.** It was trained end to end on the same task. Future versions add checks that are hard to express as rules (component values, datasheet requirements, explanations).
  It is only called when the board fits its training context (about 1,100 tokens); larger boards are reviewed by the rules alone, with a note.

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
- **32 boards from 12 open-hardware GitHub projects**: RP2040 design guide, Castor & Pollux, OLIMEX ESP32-PoE, PicoDVI, Corne and Piantor keyboards, EnvOpenPico, rp2040-dmxsun, upsy-desky, tokay-lite, TheTick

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

| | Before tuning | **Now** |
|---|---|---|
| High/medium findings on the 67 boards | 74 | **15** |
| …useful (real problem or reasonable check) | 14 (19%) | **14 (93%)** |

The 15 findings now are 14 × `decoupling` and 1 × `led_resistor`. They include:
- EEPROMs with no capacitor (rp2040-dmxsun I/O boards)
- a buffer with no capacitor (Sofle keyboard)
- a power mux input with no capacitor (One-Air-Max)
- an LED fed through a 0 Ω link (TinyTapeout demo)

The one false alarm is a battery-holder rail whose capacitor returns to `BAT-` instead of ground.

**Deliberately broken boards are caught.** In a separate test the verifier removed decoupling caps, I2C pull-ups and LED resistors, blanked footprints and left reset pins floating; each was detected.
**Fuzzing** (empty, malformed, binary, unicode or huge netlists, plus 200 random mutations of real boards) produces no crashes, only clear format errors.

The model is skipped on boards larger than its training context (14 of the 35 demos).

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

### Optional: enable the AI model (offline, about 1.9 GB)
```bash
# install Ollama: https://ollama.com
pip install -U huggingface_hub
hf download 1Manu/kicad-reviewer-qwen2.5-3b --local-dir kr --include "*.gguf" --include "Modelfile"
cd kr && ollama create kicad-reviewer -f Modelfile
```
Without the model the reviewer prints a note and runs rules only.

## Use it inside KiCad
> **Status: beta.** The core is unit-tested; the KiCad GUI integrations below still need testing across KiCad versions. Please open an issue if something breaks.

### Option A: Schematic Editor (KiCad 7, 8, 9, 10)
1. Schematic Editor → **Tools → Generate Legacy Bill of Materials** (older versions: *Generate BOM*) → **+**
2. Command line:
   ```
   python3 "/path/to/kicad-schematic-reviewer/kicad_plugin/bom_hook.py" "%I" "%O"
   ```
3. Click **Generate**. The review appears in the dialog and is saved as `<project>_review.txt`.

### Option B: PCB Editor toolbar button
Selects the affected footprints on the board.
```bash
python scripts/build_pcm.py        # → dist/kicad-schematic-reviewer-0.1.0-pcm.zip
```
KiCad → **Plugin and Content Manager → Install from File…** → choose the zip → PCB Editor → **Tools → External Plugins → Refresh Plugins**.
This uses the `pcbnew` ActionPlugin (SWIG) API. It works in **KiCad 8, 9 and 10** (checked against the KiCad 10.0.8 Python API). KiCad 11 removes this API in favour of the new IPC API, so the package is marked for KiCad < 11, and an IPC port is planned.

## Repository layout
```
reviewer/          convert.py (KiCad XML/text → netlist), rules.py, llm.py (Ollama), review.py (merge + CLI)
kicad_plugin/      bom_hook.py (Schematic Editor), plugins/__init__.py (PCB toolbar), metadata.json, icons
training/          train_kicad_free.py (v1, the published model), train_kicad_v2.py (per-rail decoupling labels)
scripts/           eval_rules.py (synthetic test set), eval_real.py (real KiCad projects), build_pcm.py
examples/          esp32_sensor_board.xml (KiCad XML with 5 planted bugs), sample_netlist.txt
data/              test.jsonl (300 held-out boards), base/finetuned scores
tests/             20 unit tests: python -m unittest discover -s tests
```

## Training (v1)
QLoRA on `unsloth/Qwen2.5-3B-Instruct-bnb-4bit` with r=32 on all attention and MLP projections (about 59.9 M trainable params).
The data was 60k synthetic netlists with injected bugs plus 10.6k examples from `AbijahKaj/kicad-netlist-sft-dataset`.
It ran for 2 epochs with max length 1,536, entirely on the **free Colab T4**, with resumable "marathon" training (checkpoints to Drive, a time guard before the 12 h limit). The output is a LoRA adapter plus a Q4_K_M GGUF.
Details: [model card](https://huggingface.co/1Manu/kicad-reviewer-qwen2.5-3b).

## Limitations
- The **rules** are verified on 67 real boards; the **model** has only been trained and tested on synthetic netlists.
- The model's 1,536-token context is too small for most real schematics (the rules have no limit).
- Some heuristics still depend on names and reference prefixes: `SDA/SCL`, `RESET/EN/BOOT`, `U/IC`, `R`, `C`, `D/LED`. Supply detection uses pin types when available.
- `decoupling` counts capacitors per rail: it notices when a rail has fewer caps than ICs, not which IC lacks one, and it can't check placement or values. Removing most (but not all) caps from a well-decoupled rail goes unnoticed.
- Five rules only. This is a pre-flight checklist, not a replacement for ERC/DRC or a human review.

## Roadmap
- [x] Fine-tuned model + GGUF on Hugging Face
- [x] Rule engine, KiCad XML converter, CLI, tests
- [x] Schematic Editor hook, PCB toolbar plugin, PCM package
- [x] v2 labels (per-rail decoupling)
- [x] Rules tuned and hand-verified on 67 real KiCad boards (93% of high/medium findings useful)
- [ ] Retrain the model on v2 labels and on real boards labelled by the rule engine
- [ ] More checks (USB-C, crystals, regulators, protection)
- [ ] KiCad IPC API plugin (KiCad 11)

## License
Code: MIT (see `LICENSE`). The model weights on Hugging Face are derived from Qwen2.5-3B-Instruct and follow the Qwen Research License.

Made by [manuJL](https://github.com/manuJL) · model on Hugging Face: [1Manu](https://huggingface.co/1Manu)
