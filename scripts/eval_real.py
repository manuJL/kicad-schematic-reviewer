"""Run the rule engine on real KiCad projects and summarise the findings.

    python scripts/eval_real.py /path/to/projects [--details]

Every *.kicad_pro under the folder is exported with kicad-cli and reviewed (rules only).
Used to tune the rules on KiCad's official demo projects (gitlab.com/kicad/code/kicad, demos/).
"""
import glob
import os
import shutil
import sys
import tempfile
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from reviewer.convert import load, to_text  # noqa: E402
from reviewer.review import estimate_tokens, export_xml  # noqa: E402
from reviewer.rules import check  # noqa: E402


def main(root, details=False):
    total, boards = Counter(), 0
    for pro in sorted(glob.glob(os.path.join(root, "**", "*.kicad_pro"), recursive=True)):
        sch = pro[: -len(".kicad_pro")] + ".kicad_sch"
        if not os.path.isfile(sch):
            continue
        name = os.path.basename(sch)[:-10]
        tmp = tempfile.mkdtemp(prefix="kicad_review_")
        try:
            comps, nets, meta = load(export_xml(sch, tmp))
        except Exception as e:  # noqa: BLE001
            print(f"{name:32} export failed: {e}")
            continue
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        boards += 1
        issues = check(comps, nets, meta)
        by = Counter(f"{i['rule']}:{i['severity']}" for i in issues)
        total.update(by)
        tokens = estimate_tokens(to_text(comps, nets))
        print(f"{name:32} {len(comps):5} parts {len(nets):5} nets ~{tokens:6} tokens  {dict(by) or 'clean'}")
        if details:
            for i in issues:
                print(f"      [{i['severity']:6}] {i['rule']:13} {i['ref']}")
    print(f"\n{boards} boards. Findings by rule:severity: {dict(sorted(total.items()))}")


if __name__ == "__main__":
    main(sys.argv[1], "--details" in sys.argv)
