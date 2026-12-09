"""Client for the fine-tuned model served by Ollama (standard library only).

Set up once:
    hf download 1Manu/kicad-reviewer-qwen2.5-3b --local-dir kr --include "*.gguf" --include "Modelfile"
    cd kr && ollama create kicad-reviewer -f Modelfile
"""
import json
import os
import re
import urllib.request

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/chat")
MODEL = os.environ.get("KICAD_REVIEWER_MODEL", "kicad-reviewer")


def ask_model(netlist_text, timeout=120):
    """Return the model's issue list, or None if Ollama/the model is unavailable.

    The system prompt and temperature 0 come from the Modelfile.
    """
    body = {
        "model": MODEL,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0},
        "messages": [{"role": "user", "content": netlist_text}],
    }
    req = urllib.request.Request(OLLAMA_URL, json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            content = json.load(r)["message"]["content"]
        match = re.search(r"\{.*\}", content, re.S)
        issues = json.loads(match.group(0)).get("issues", []) if match else []
        return [i for i in issues if isinstance(i, dict) and "rule" in i and "ref" in i]
    except Exception:
        return None
