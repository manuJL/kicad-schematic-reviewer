"""Build a zip that KiCad's Plugin and Content Manager can install ("Install from File...").

Layout inside the zip:
    metadata.json
    plugins/__init__.py, plugins/icon.png, plugins/reviewer/*.py
    resources/icon.png
"""
import json
import os
import zipfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def main():
    meta = json.load(open(os.path.join(ROOT, "kicad_plugin/metadata.json")))
    version = meta["versions"][0]["version"]
    os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
    out = os.path.join(ROOT, "dist", f"kicad-schematic-reviewer-{version}-pcm.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(os.path.join(ROOT, "kicad_plugin/metadata.json"), "metadata.json")
        z.write(os.path.join(ROOT, "kicad_plugin/plugins/__init__.py"), "plugins/__init__.py")
        z.write(os.path.join(ROOT, "kicad_plugin/plugins/icon.png"), "plugins/icon.png")
        z.write(os.path.join(ROOT, "kicad_plugin/resources/icon.png"), "resources/icon.png")
        z.write(os.path.join(ROOT, "kicad_plugin/bom_hook.py"), "plugins/bom_hook.py")
        for f in sorted(os.listdir(os.path.join(ROOT, "reviewer"))):
            if f.endswith(".py"):
                z.write(os.path.join(ROOT, "reviewer", f), f"plugins/reviewer/{f}")
    print("Built", out)
    for name in zipfile.ZipFile(out).namelist():
        print("  ", name)


if __name__ == "__main__":
    main()
