import os
import re
import json
import pathlib

import checker

# orchestrator. decides whether a case can be answered by the rule checker alone
# or needs to go to the llm, builds the prompt, and normalises whatever comes back
# into the same six fields so the dashboard never has to care which path was taken.

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "system_config.json"
PROMPT_PATH = ROOT / "prompts" / "diagnose_prompt.md"

REQUIRED_FIELDS = ["root_cause", "osi_layer", "confidence", "evidence", "next_command", "fix_steps"]

# commands we refuse to pass through to the operator no matter who suggested them
BLOCKED = [
    r"\breload\b",
    r"erase\s+startup-config",
    r"write\s+erase",
    r"format\s+flash",
    r"delete\s+flash",
]


def load_env_file():
    # reads a .env in the project root if there is one. keeps the api key out of
    # config/system_config.json, which gets committed and submitted. a real
    # environment variable always wins over the file.
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip().strip('"').strip("'")
        if name and name not in os.environ:
            os.environ[name] = value


load_env_file()


def load_config():
    with open(CONFIG_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def load_prompt():
    text = PROMPT_PATH.read_text(encoding="utf-8")
    # the file is documentation as well as a template, so split on the markers
    system_part = text.split("## SYSTEM", 1)[1].split("---\n\n## CASE", 1)[0]
    case_part = text.split("## CASE", 1)[1]
    return system_part.strip(), case_part.strip()


def build_prompt(case, checker_result):
    system_part, case_part = load_prompt()
    if checker_result["findings"]:
        hint = "\n".join(
            "- [%s] %s (evidence: %s)" % (f["rule_id"], f["root_cause"], f["evidence"])
            for f in checker_result["findings"]
        )
    else:
        hint = "- none, no deterministic rule matched this output"

    filled = case_part
    for key in ["symptom", "topology_note", "show_outputs", "severity"]:
        filled = filled.replace("{{%s}}" % key, str(case.get(key, "")))
    filled = filled.replace("{{checker_hint}}", hint)
    return system_part, filled


def strip_fences(raw):
    raw = raw or ""
    # reasoning models sometimes emit their chain of thought inline before the
    # answer. that thinking usually contains braces of its own, so it has to go
    # before we start hunting for the json object.
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE)
    raw = re.sub(r"<think>.*", "", raw, flags=re.DOTALL | re.IGNORECASE)
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?", "", raw).strip()
    raw = re.sub(r"```$", "", raw).strip()
    return raw


def parse_response(raw):
    text = strip_fences(raw)
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # models sometimes wrap the object in a sentence, grab the outermost braces
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            pass
    # last resort, scan for the first balanced object in the text
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        depth = 0
        for j in range(i, len(text)):
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[i : j + 1])
                    except json.JSONDecodeError:
                        break
        break
    return None


def is_blocked(step):
    return any(re.search(p, step, re.IGNORECASE) for p in BLOCKED)


def sanitise(result):
    # drop anything destructive before it reaches the ui
    steps = result.get("fix_steps") or []
    if isinstance(steps, str):
        steps = [steps]
    kept, removed = [], []
    for s in steps:
        (removed if is_blocked(str(s)) else kept).append(str(s))
    result["fix_steps"] = kept
    result["blocked_steps"] = removed
    try:
        result["confidence"] = round(float(result.get("confidence", 0)), 2)
    except (TypeError, ValueError):
        result["confidence"] = 0.0
    for f in REQUIRED_FIELDS:
        result.setdefault(f, "")
    return result


def from_checker(checker_result):
    top = checker_result["findings"][0]
    out = {
        "root_cause": top["root_cause"],
        "osi_layer": top["osi_layer"],
        "confidence": top["confidence"],
        "evidence": top["evidence"],
        "next_command": top["next_command"],
        "fix_steps": list(top["fix_steps"]),
        "source": "rule_engine",
        "rule_id": top["rule_id"],
    }
    if len(checker_result["findings"]) > 1:
        out["secondary_findings"] = [f["rule_id"] for f in checker_result["findings"][1:]]
    return sanitise(out)


def call_llm(system_msg, user_msg, cfg):
    # openai compatible chat completions. works with openai, groq, openrouter and
    # a local ollama server, whatever base_url points at in system_config.json.
    import requests

    key = os.environ.get(cfg["llm"]["api_key_env"], "")
    if not key:
        raise RuntimeError("no api key in $%s" % cfg["llm"]["api_key_env"])

    payload = {
        "model": cfg["llm"]["model"],
        "temperature": cfg["llm"]["temperature"],
        "max_tokens": cfg["llm"]["max_tokens"],
        "messages": [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_msg},
        ],
    }
    # optional. openrouter uses this to control thinking models. deepseek v4
    # thinks by default and reasoning tokens eat into max_tokens, so without
    # this the answer can come back empty.
    if cfg["llm"].get("reasoning"):
        payload["reasoning"] = cfg["llm"]["reasoning"]

    resp = requests.post(
        cfg["llm"]["base_url"].rstrip("/") + "/chat/completions",
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        json=payload,
        timeout=cfg["llm"]["timeout_seconds"],
    )
    if resp.status_code >= 400:
        # openrouter puts the useful part in the body, not the status line
        raise RuntimeError("HTTP %d: %s" % (resp.status_code, resp.text[:300]))
    data = resp.json()
    if "error" in data and "choices" not in data:
        raise RuntimeError(str(data["error"])[:200])

    msg = data["choices"][0]["message"]
    content = (msg.get("content") or "").strip()
    if not content:
        # the model spent its whole budget thinking. the reasoning field may
        # still hold the answer, and it is better to try than to give up.
        content = (msg.get("reasoning") or "").strip()
        if not content:
            finish = data["choices"][0].get("finish_reason", "unknown")
            raise RuntimeError(
                "empty response, finish_reason=%s. raise max_tokens or set "
                "llm.reasoning.enabled to false in system_config.json" % finish
            )
    return content


def diagnose(case, allow_llm=True, force_llm=False):
    cfg = load_config()
    checker_result = checker.run_checks(case.get("show_outputs", ""), case.get("topology_note", ""))

    top_conf = checker_result["findings"][0]["confidence"] if checker_result["findings"] else 0.0
    threshold = cfg["thresholds"]["rule_confidence_floor"]

    # the rule engine wins when it is confident. the llm is for the cases where no
    # rule fired or the best rule is shaky, because a regex cannot reason about
    # whether an acl that parses fine is actually too permissive.
    # force_llm overrides that shortcut. it exists so we can measure the model on
    # every case instead of only on the one the rules miss, which is the whole
    # point of the second review session in the audit log.
    if top_conf >= threshold and not force_llm:
        out = from_checker(checker_result)
        out["checker_status"] = checker_result["status"]
        return out

    if not allow_llm:
        out = from_checker(checker_result) if checker_result["findings"] else _empty(case)
        out["source"] = "rule_engine_offline"
        out["checker_status"] = checker_result["status"]
        out["note"] = "no rule matched and llm calls are switched off"
        return out

    system_msg, user_msg = build_prompt(case, checker_result)
    try:
        raw = call_llm(system_msg, user_msg, cfg)
    except Exception as e:
        out = from_checker(checker_result) if checker_result["findings"] else _empty(case)
        out["source"] = "rule_engine_fallback"
        out["checker_status"] = checker_result["status"]
        out["note"] = "llm call failed (%s), showing rule output only" % e
        return out

    parsed = parse_response(raw)
    if parsed is None:
        out = from_checker(checker_result) if checker_result["findings"] else _empty(case)
        out["source"] = "rule_engine_fallback"
        out["checker_status"] = checker_result["status"]
        out["note"] = "llm returned unparseable output"
        out["raw_response"] = raw[:500]
        return out

    parsed["source"] = "llm"
    parsed["checker_status"] = checker_result["status"]
    parsed["rule_id"] = checker_result["findings"][0]["rule_id"] if checker_result["findings"] else "-"
    return sanitise(parsed)


def _empty(case):
    return sanitise(
        {
            "root_cause": "No deterministic rule matched and no model answer is available",
            "osi_layer": "",
            "confidence": 0.0,
            "evidence": case.get("show_outputs", ""),
            "next_command": "show running-config",
            "fix_steps": [],
        }
    )


def load_cases():
    import pandas as pd

    df = pd.read_csv(ROOT / "data" / "cases.csv")
    df.columns = [c.strip() for c in df.columns]
    for c in df.columns:
        df[c] = df[c].astype(str).str.strip()
    return df


if __name__ == "__main__":
    df = load_cases()
    for _, row in df.iterrows():
        res = diagnose(row.to_dict(), allow_llm=False)
        print("%-8s %-20s conf=%.2f  %s" % (row["case_id"], res["source"], res["confidence"], res["root_cause"]))