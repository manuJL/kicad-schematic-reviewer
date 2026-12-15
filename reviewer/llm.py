"""Client for the fine-tuned model served by Ollama (standard library only).

Set up once:
    hf download 1Manu/kicad-reviewer-qwen2.5-3b --local-dir kr --include "*.gguf" --include "Modelfile"
    cd kr && ollama create kicad-reviewer -f Modelfile
"""
import json
import os
import urllib.request

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/chat")
MODEL = os.environ.get("KICAD_REVIEWER_MODEL", "kicad-reviewer")


class ModelOutputError(ValueError):
    """The model answered, but not with the expected JSON."""


def ask_model(netlist_text, timeout=120):
    """Return the model's issue list, or None if Ollama/the model is unavailable.

    Raises ModelOutputError if the model answers with something that is not the expected JSON.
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
    except Exception:  # noqa: BLE001  connection refused, timeout, no such model, odd server reply
        return None
    return parse_issues(content)


def parse_issues(content):
    """The issue list in the model's reply (the first JSON object in it)."""
    start = content.find("{") if isinstance(content, str) else -1
    if start < 0:
        raise ModelOutputError("no JSON object")
    try:
        data, _end = json.JSONDecoder().raw_decode(content, start)
    except ValueError as e:
        raise ModelOutputError(f"invalid JSON: {e.msg}") from None
    issues = data.get("issues") if isinstance(data, dict) else None
    if issues is None:
        issues = []
    if not isinstance(issues, list):
        raise ModelOutputError("'issues' is not a list")
    return [i for i in issues if isinstance(i, dict) and "rule" in i and "ref" in i]
