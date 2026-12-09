# train_kicad_v2.py — KiCad Design Reviewer fine-tune v2, Colab FREE tier (T4)
# v2 change: `decoupling` is labelled per SUPPLY RAIL, not per IC. In v1 the netlist could not
# tell which IC was missing its capacitor (all ICs and caps share one rail), so ~12% of test
# labels were unlearnable. v2 labels are fully determined by the netlist.
# Resumable marathon: run the same command every session until DONE appears.
import os, sys, json, time, random, signal, glob, re, inspect
from collections import defaultdict

# ───────────────────────── CONFIG (env vars override) ─────────────────────────
E = os.environ.get
MODEL       = E("MODEL", "unsloth/Qwen2.5-3B-Instruct-bnb-4bit")
N_SYNTH     = int(E("N_SYNTH", 60000))
REAL_FRAC   = float(E("REAL_FRAC", 0.15))
N_TEST      = int(E("N_TEST", 300))
N_EVAL_BASE = int(E("N_EVAL_BASE", 100))
MAX_LEN     = int(E("MAX_LEN", 1536))
BATCH       = int(E("BATCH", 2))
GRAD_ACC    = int(E("GRAD_ACC", 8))
EPOCHS      = float(E("EPOCHS", 2))
LR          = float(E("LR", 2e-4))
LORA_R      = int(E("LORA_R", 32))
SAVE_STEPS  = int(E("SAVE_STEPS", 100))
SAVE_MIN    = float(E("SAVE_MIN", 30))      # also save every N minutes
MAX_HOURS   = float(E("MAX_HOURS", 11))     # stop before 12h free-tier kill
EVAL_BASE   = int(E("EVAL_BASE", 1))
EXPORT_GGUF = int(E("EXPORT_GGUF", 1))
SEED        = 42

ROOT = E("OUT_DIR", "/content/drive/MyDrive/kicad-v2")
CKPT, DATA, FINAL = f"{ROOT}/checkpoints", f"{ROOT}/data", f"{ROOT}/final"
for d in (CKPT, DATA, FINAL):
    os.makedirs(d, exist_ok=True)
START = time.time()

def log(msg):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(f"{ROOT}/progress.log", "a") as f:
        f.write(line + "\n")

if not os.path.isdir("/content/drive/MyDrive"):
    log("WARNING: Google Drive not mounted — progress will be LOST on disconnect. Run `colab drivemount` first.")

if os.path.exists(f"{ROOT}/DONE"):
    log("DONE marker found — training already finished. Delete it to retrain.")
    sys.exit(0)

SYSTEM = ("You are a KiCad schematic reviewer. Given a netlist, list every design issue. "
          "Rules: decoupling (supply rail with fewer capacitors to GND than ICs; ref = the rail net), i2c_pullup (SDA/SCL net "
          "without resistor to supply), led_resistor (LED without series resistor), footprint "
          "(component without footprint), floating (RESET/EN/BOOT pin connected to nothing else). "
          'Reply ONLY with JSON: {"issues":[{"rule":str,"ref":str,"severity":"low|medium|high"}]}. '
          'If none, reply {"issues":[]}.')

# ───────────────────────── SYNTHETIC DATA ─────────────────────────
ICS = [("ATmega328P", "Package_QFP:TQFP-32_7x7mm_P0.8mm"), ("STM32F103C8T6", "Package_QFP:LQFP-48_7x7mm_P0.5mm"),
       ("ESP32-WROOM-32", "RF_Module:ESP32-WROOM-32"), ("RP2040", "Package_DFN_QFN:QFN-56-1EP_7x7mm_P0.4mm"),
       ("BME280", "Package_LGA:Bosch_LGA-8_2.5x2.5mm_P0.65mm"), ("MPU-6050", "Sensor_Motion:InvenSense_QFN-24_4x4mm_P0.5mm"),
       ("SSD1306", "Display:OLED-128x64"), ("AMS1117-3.3", "Package_TO_SOT_SMD:SOT-223-3_TabPin2"),
       ("CH340G", "Package_SO:SOIC-16_3.9x9.9mm_P1.27mm"), ("24LC256", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm")]
CAP_FP = "Capacitor_SMD:C_0603_1608Metric"
RES_FP = "Resistor_SMD:R_0603_1608Metric"
LED_FP = "LED_SMD:LED_0805_2012Metric"
BUGS = ["decoupling", "i2c_pullup", "led_resistor", "footprint", "floating"]

def make_example(rng):
    comps, nets = {}, defaultdict(list)
    cnt = defaultdict(int)
    def ref(p):
        cnt[p] += 1
        return f"{p}{cnt[p]}"
    def add(r, v, fp): comps[r] = [v, fp]
    def con(net, r, pin): nets[net].append(f"{r}.{pin}")

    rail = rng.choice(["+3V3", "+5V", "VCC", "3V3", "+3.3V"])
    gnd = rng.choice(["GND", "GND", "/GND"])
    sda, scl = rng.choice([("SDA", "SCL"), ("I2C_SDA", "I2C_SCL"), ("/SDA", "/SCL")])
    bugs = set(rng.sample(BUGS, rng.choice([0, 1, 1, 2, 2, 3])))
    issues = []

    ics = []
    for i in range(rng.randint(1, 4)):
        v, fp = ICS[0] if i == 0 else rng.choice(ICS)
        u = ref("U"); add(u, v, fp); ics.append(u)
        con(rail, u, rng.randint(1, 8)); con(gnd, u, rng.randint(9, 16))
    victim = rng.choice(ics) if "decoupling" in bugs else None
    for u in ics:
        if u == victim:
            issues.append({"rule": "decoupling", "ref": rail, "severity": "high"}); continue  # v2: rail
        c = ref("C"); add(c, rng.choice(["100nF", "0.1uF", "1uF", "10uF"]), CAP_FP)
        con(rail, c, 1); con(gnd, c, 2)

    mcu = ics[0]
    con(sda, mcu, 27); con(scl, mcu, 28)
    for u in ics[1:]:
        if rng.random() < 0.6:
            con(sda, u, 20); con(scl, u, 21)
    missing = rng.choice([sda, scl]) if "i2c_pullup" in bugs else None
    for net in (sda, scl):
        if net == missing:
            issues.append({"rule": "i2c_pullup", "ref": net, "severity": "high"}); continue
        r = ref("R"); add(r, rng.choice(["4.7k", "2.2k", "10k"]), RES_FP)
        con(net, r, 1); con(rail, r, 2)

    d = ref("D"); add(d, rng.choice(["LED", "LED_Red", "LED_Green"]), LED_FP)
    ctrl = rng.choice(["LED_CTRL", "/LED", "STATUS_LED"])
    con(ctrl, mcu, rng.randint(30, 40))
    if "led_resistor" in bugs:
        con(ctrl, d, 1)
        issues.append({"rule": "led_resistor", "ref": d, "severity": "high"})
    else:
        r = ref("R"); add(r, rng.choice(["220", "330", "1k"]), RES_FP)
        con(ctrl, r, 1); con(f"Net-({d}-A)", r, 2); con(f"Net-({d}-A)", d, 1)
    con(gnd, d, 2)

    rst = rng.choice(["RESET", "/RESET", "NRST", "EN", "BOOT0"])
    con(rst, mcu, 29)
    if "floating" in bugs:
        issues.append({"rule": "floating", "ref": mcu, "severity": "medium"})
    else:
        r = ref("R"); add(r, "10k", RES_FP); con(rst, r, 1); con(rail, r, 2)

    for _ in range(rng.randint(0, 4)):  # neutral GPIO links for variety
        if len(ics) > 1:
            a, b = rng.sample(ics, 2); n = f"GPIO{rng.randint(0, 30)}"
            con(n, a, rng.randint(40, 60)); con(n, b, rng.randint(40, 60))

    if "footprint" in bugs:
        v = rng.choice([r for r in comps if not any(i["ref"] == r for i in issues)] or list(comps))
        comps[v][1] = ""
        issues.append({"rule": "footprint", "ref": v, "severity": "medium"})

    cl = list(comps.items()); rng.shuffle(cl)
    nl = list(nets.items()); rng.shuffle(nl)
    text = "COMPONENTS:\n" + "\n".join(f"{r} {v} fp={fp or '<none>'}" for r, (v, fp) in cl)
    text += "\nNETS:\n" + "\n".join(f"{n}: {' '.join(p)}" for n, p in nl)
    issues.sort(key=lambda i: (i["rule"], i["ref"]))
    return text, json.dumps({"issues": issues})

def to_msgs(netlist, answer):
    return {"messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": netlist},
                         {"role": "assistant", "content": answer}]}

def load_real(n_want):
    out = []
    try:
        from datasets import load_dataset
        ds = load_dataset("AbijahKaj/kicad-netlist-sft-dataset", split="train")
        ds = ds.shuffle(seed=SEED).select(range(min(n_want * 2, len(ds))))
        for row in ds:
            if len(out) >= n_want: break
            if "messages" in row and isinstance(row["messages"], list):
                m = [x for x in row["messages"] if x.get("role") in ("system", "user", "assistant")]
                if any(x["role"] == "assistant" for x in m):
                    out.append({"messages": m})
                continue
            q = next((row[k] for k in ("prompt", "instruction", "input", "question") if row.get(k)), None)
            a = next((row[k] for k in ("output", "response", "completion", "answer") if row.get(k)), None)
            if q and a:
                out.append({"messages": [{"role": "user", "content": str(q)},
                                         {"role": "assistant", "content": str(a)}]})
        log(f"Loaded {len(out)} real examples")
    except Exception as ex:
        log(f"Real dataset skipped: {ex}")
    return out

train_p, test_p = f"{DATA}/train.jsonl", f"{DATA}/test.jsonl"
if not (os.path.exists(train_p) and os.path.exists(test_p)):
    log(f"Building dataset: {N_SYNTH} synthetic + {REAL_FRAC:.0%} real")
    rng = random.Random(SEED)
    rows = [to_msgs(*make_example(rng)) for _ in range(N_SYNTH)]
    rows += load_real(int(N_SYNTH * REAL_FRAC / (1 - REAL_FRAC)))
    rng.shuffle(rows)
    trng = random.Random(SEED + 1)
    test = [dict(zip(("netlist", "answer"), make_example(trng))) for _ in range(N_TEST)]
    with open(train_p + ".tmp", "w") as f:
        for r in rows: f.write(json.dumps(r) + "\n")
    with open(test_p, "w") as f:
        for r in test: f.write(json.dumps(r) + "\n")
    os.replace(train_p + ".tmp", train_p)
    log(f"Dataset cached: {len(rows)} train / {len(test)} test")
else:
    log("Using cached dataset from Drive")

# ───────────────────────── MODEL ─────────────────────────
from unsloth import FastLanguageModel, is_bfloat16_supported
from unsloth.chat_templates import train_on_responses_only
import torch
from datasets import load_dataset
from transformers import TrainerCallback
from trl import SFTTrainer, SFTConfig

model, tok = FastLanguageModel.from_pretrained(MODEL, max_seq_length=MAX_LEN, load_in_4bit=True)
model.generation_config.max_length = None

test_rows = [json.loads(l) for l in open(test_p)]

def issue_set(s):
    try:
        m = re.search(r"\{.*\}", s, re.S)
        return {(i["rule"], i["ref"]) for i in json.loads(m.group(0))["issues"]}, True
    except Exception:
        return None, False

def evaluate(m, rows, name):
    FastLanguageModel.for_inference(m)
    ok = valid = 0
    for i, r in enumerate(rows):
        msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": r["netlist"]}]
        ids = tok.apply_chat_template(msgs, add_generation_prompt=True, return_tensors="pt").to("cuda")
        with torch.no_grad():
            out = m.generate(input_ids=ids, max_new_tokens=256, do_sample=False)
        pred, v = issue_set(tok.decode(out[0][ids.shape[1]:], skip_special_tokens=True))
        gold, _ = issue_set(r["answer"])
        valid += v; ok += (v and pred == gold)
        if (i + 1) % 25 == 0: log(f"[eval {name}] {i+1}/{len(rows)}")
    res = {"model": name, "n": len(rows), "json_valid": valid / len(rows), "exact_match": ok / len(rows)}
    json.dump(res, open(f"{FINAL}/{name}_score.json", "w"), indent=2)
    log(f"[eval {name}] {res}")
    return res

if EVAL_BASE and not os.path.exists(f"{FINAL}/base_score.json"):
    evaluate(model, test_rows[:N_EVAL_BASE], "base")

model = FastLanguageModel.get_peft_model(
    model, r=LORA_R, lora_alpha=LORA_R, lora_dropout=0,
    target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
    use_gradient_checkpointing="unsloth", random_state=SEED)
FastLanguageModel.for_training(model)

ds = load_dataset("json", data_files=train_p, split="train")
ds = ds.map(lambda b: {"text": [tok.apply_chat_template(m, tokenize=False) for m in b["messages"]]},
            batched=True, remove_columns=ds.column_names)

# ───────────────────────── SAFETY: time limit + signals ─────────────────────────
STOP = {"flag": False}
def _sig(*_):
    log("Signal received — saving checkpoint and stopping")
    STOP["flag"] = True
signal.signal(signal.SIGTERM, _sig)
signal.signal(signal.SIGINT, _sig)

class Guard(TrainerCallback):
    def __init__(self): self.last = time.time()
    def on_step_end(self, args, state, control, **kw):
        now = time.time()
        if STOP["flag"] or now - START > MAX_HOURS * 3600:
            STOP["flag"] = True
            control.should_save = True
            control.should_training_stop = True
        elif now - self.last > SAVE_MIN * 60:
            control.should_save = True
            self.last = now
        if state.global_step % 10 == 0:
            el = (now - START) / 3600
            log(f"[train] step {state.global_step}/{state.max_steps} | session {el:.2f}h")
        return control

def latest_ckpt():
    good = [d for d in glob.glob(f"{CKPT}/checkpoint-*")
            if os.path.exists(f"{d}/trainer_state.json") and
            glob.glob(f"{d}/adapter_model.*")]
    return max(good, key=lambda d: int(d.rsplit("-", 1)[1])) if good else None

cfg = dict(output_dir=CKPT, per_device_train_batch_size=BATCH, gradient_accumulation_steps=GRAD_ACC,
           num_train_epochs=EPOCHS, learning_rate=LR, lr_scheduler_type="cosine", warmup_ratio=0.03,
           optim="adamw_8bit", weight_decay=0.01, logging_steps=10, save_strategy="steps",
           save_steps=SAVE_STEPS, save_total_limit=3, fp16=not is_bfloat16_supported(),
           bf16=is_bfloat16_supported(), seed=SEED, report_to="none", dataset_text_field="text",
           packing=False)
params = inspect.signature(SFTConfig.__init__).parameters
cfg["max_seq_length" if "max_seq_length" in params else "max_length"] = MAX_LEN
targs = SFTConfig(**{k: v for k, v in cfg.items() if k in params or k in ("max_seq_length", "max_length")})

tkw = {"processing_class" if "processing_class" in inspect.signature(SFTTrainer.__init__).parameters
       else "tokenizer": tok}
trainer = SFTTrainer(model=model, train_dataset=ds, args=targs, callbacks=[Guard()], **tkw)
trainer = train_on_responses_only(trainer, instruction_part="<|im_start|>user\n",
                                  response_part="<|im_start|>assistant\n")


ck = latest_ckpt()
log(f"Resuming from {ck}" if ck else "Starting fresh training")
trainer.train(resume_from_checkpoint=ck)

st = trainer.state
finished = st.global_step >= st.max_steps and not STOP["flag"]

if not finished:
    trainer.save_model(f"{FINAL}/adapter_partial")
    tok.save_pretrained(f"{FINAL}/adapter_partial")
    log(f"Session paused at step {st.global_step}/{st.max_steps}. Partial adapter saved. "
        f"Run the same command again to resume.")
    sys.exit(0)

# ───────────────────────── FINISH ─────────────────────────
model.save_pretrained(f"{FINAL}/adapter"); tok.save_pretrained(f"{FINAL}/adapter")
log("Training complete — adapter saved")
evaluate(model, test_rows, "finetuned")
if EXPORT_GGUF:
    try:
        model.save_pretrained_gguf(f"{FINAL}/gguf", tok, quantization_method="q4_k_m")
        log("GGUF exported")
    except Exception as ex:
        log(f"GGUF export failed (adapter is still saved): {ex}")
open(f"{ROOT}/DONE", "w").write(time.ctime())
log("ALL DONE")
