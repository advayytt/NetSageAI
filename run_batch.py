import sys
import csv
import json
import pathlib
import argparse
import datetime

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

import engine  # noqa: E402
import checker  # noqa: E402

# runs every case through the engine and writes output/ai_results.csv.
# this is what we used to build the audit log rather than clicking through
# thirty cases in the ui one at a time.

OUT_COLUMNS = [
    "case_id",
    "concept_tag",
    "severity",
    "source",
    "rule_id",
    "checker_status",
    "confidence",
    "ai_root_cause",
    "ai_osi_layer",
    "expected_fault",
    "expected_osi_layer",
    "layer_match",
    "rule_root_cause",
    "fix_steps",
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true", help="allow llm fallback for low confidence cases")
    ap.add_argument("--force-llm", action="store_true",
                    help="send every case to the model, not just the ones no rule matched")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    default_out = "ai_results_llm.csv" if args.force_llm else "ai_results.csv"
    args.out = args.out or str(ROOT / "output" / default_out)
    allow = args.llm or args.force_llm

    df = engine.load_cases()
    rows = []
    for _, case in df.iterrows():
        c = case.to_dict()
        res = engine.diagnose(c, allow_llm=allow, force_llm=args.force_llm)
        rules = checker.run_checks(c["show_outputs"], c["topology_note"])
        rule_cause = rules["findings"][0]["root_cause"] if rules["findings"] else ""
        rows.append(
            {
                "case_id": c["case_id"],
                "concept_tag": c["concept_tag"],
                "severity": c["severity"],
                "source": res["source"],
                "rule_id": res.get("rule_id", "-"),
                "checker_status": res.get("checker_status", ""),
                "confidence": res["confidence"],
                "ai_root_cause": res["root_cause"],
                "ai_osi_layer": res["osi_layer"],
                "expected_fault": c["expected_fault"],
                "expected_osi_layer": c["osi_layer"],
                "layer_match": res["osi_layer"].strip().lower() == c["osi_layer"].strip().lower(),
                "rule_root_cause": rule_cause,
                "fix_steps": " | ".join(res["fix_steps"]),
            }
        )

    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=OUT_COLUMNS)
        w.writeheader()
        w.writerows(rows)

    by_source = {}
    for r in rows:
        by_source[r["source"]] = by_source.get(r["source"], 0) + 1
    layer_ok = sum(1 for r in rows if r["layer_match"])

    print("wrote %d rows to %s" % (len(rows), out))
    print("source breakdown: %s" % json.dumps(by_source))
    print("osi layer matched the lab answer on %d of %d cases" % (layer_ok, len(rows)))


if __name__ == "__main__":
    main()
