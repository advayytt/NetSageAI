import csv
import json
import pathlib
import datetime

import pandas as pd
import streamlit as st

import engine
import checker

ROOT = pathlib.Path(__file__).resolve().parents[1]
REVIEW_LOG_RULES = ROOT / "output" / "review_log.csv"
REVIEW_LOG_LLM = ROOT / "output" / "review_log_llm.csv"

LOG_COLUMNS = [
    "timestamp",
    "case_id",
    "ai_root_cause",
    "expected_fault",
    "source",
    "confidence",
    "action",
    "final_commands",
    "reviewer_note",
]

st.set_page_config(page_title="NetSage AI", layout="wide")


def load_review_log(path):
    if not path.exists():
        return pd.DataFrame(columns=LOG_COLUMNS)
    try:
        return pd.read_csv(path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame(columns=LOG_COLUMNS)


def append_review(row, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or path.stat().st_size == 0
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=LOG_COLUMNS)
        if new:
            w.writeheader()
        w.writerow(row)


cases = engine.load_cases()

st.title("NetSage AI")
st.caption("Packet Tracer fault diagnosis with a human sign-off before anything gets applied")

# ---------------- sidebar ----------------

st.sidebar.header("Case")
case_id = st.sidebar.selectbox("Select case", cases["case_id"].tolist())
case = cases[cases["case_id"] == case_id].iloc[0].to_dict()

st.sidebar.header("Session")
mode = st.sidebar.radio(
    "Diagnosis mode",
    ["A - Rule engine only", "B - Always ask the model"],
    help="Session A measures the deterministic rules. Session B measures the model "
         "on every case so its own error rate can be counted.",
)
session_b = mode.startswith("B")
use_llm = session_b or st.sidebar.checkbox("Allow LLM fallback for unmatched cases", value=False)

review_log_path = REVIEW_LOG_LLM if session_b else REVIEW_LOG_RULES
if session_b:
    st.sidebar.warning("Every case goes to the model. Needs NETSAGE_API_KEY and takes ~30-60s per case.")
st.sidebar.divider()
st.sidebar.caption("Reviews append to output/%s" % review_log_path.name)

tab_diag, tab_dash, tab_log = st.tabs(["Diagnose", "Dashboard", "Review log"])

# ---------------- diagnose ----------------

with tab_diag:
    left, right = st.columns([1, 1])

    with left:
        st.subheader("Reported problem")
        st.write("**Symptom**")
        st.write(case["symptom"])
        st.write("**Topology note**")
        st.write(case["topology_note"])
        st.write("**Captured show output**")
        st.code(case["show_outputs"].replace("; ", "\n"), language="text")
        st.write("Severity: %s  |  Concept: %s" % (case["severity"], case["concept_tag"]))

    with right:
        st.subheader("Rule checker")
        rules = checker.run_checks(case["show_outputs"], case["topology_note"])
        if rules["status"] == "ERRORS_DETECTED":
            st.error("%s - %d rule(s) fired" % (rules["status"], rules["rule_count"]))
        else:
            st.warning("NO_RULE_MATCH - this case needs the model")
        for f in rules["findings"]:
            st.write("`%s` %s" % (f["rule_id"], f["root_cause"]))
            st.caption("matched on: %s" % f["evidence"])

    st.divider()

    if st.button("Run diagnosis", type="primary"):
        with st.spinner("Diagnosing"):
            st.session_state["result"] = engine.diagnose(
                case, allow_llm=use_llm, force_llm=session_b)
            st.session_state["result_case"] = case_id

    if st.session_state.get("result") and st.session_state.get("result_case") == case_id:
        res = st.session_state["result"]

        st.subheader("Diagnosis")
        c1, c2, c3 = st.columns(3)
        c1.metric("OSI layer", res["osi_layer"] or "-")
        c2.metric("Confidence", "%.2f" % res["confidence"])
        c3.metric("Source", res["source"])

        if res.get("note"):
            st.info(res["note"])
        if res["confidence"] < 0.6:
            st.warning("Low confidence. Confirm with the next command before applying anything.")

        st.write("**Root cause**")
        st.write(res["root_cause"])
        st.write("**Evidence**")
        st.code(res["evidence"], language="text")
        st.write("**Next command to confirm**")
        st.code(res["next_command"], language="text")

        if res.get("blocked_steps"):
            st.error("Blocked %d destructive command(s): %s" % (len(res["blocked_steps"]), res["blocked_steps"]))

        st.write("**Proposed fix**")
        default_cli = "\n".join(res["fix_steps"])
        edited = st.text_area("Edit before approving if needed", value=default_cli, height=140)

        with st.expander("Raw JSON"):
            st.json({k: v for k, v in res.items() if k != "raw_response"})

        with st.expander("Known correct answer (lab reference)"):
            st.write(case["expected_fault"])
            st.caption("Expected layer: %s" % case["osi_layer"])

        st.divider()
        st.subheader("Human review")
        note = st.text_input("Reviewer note", placeholder="why you accepted, edited or rejected this")

        b1, b2, b3 = st.columns(3)
        action = None
        if b1.button("Accept"):
            action = "Accepted"
        if b2.button("Save edit"):
            action = "Edited"
        if b3.button("Reject"):
            action = "Rejected"

        if action:
            if action == "Rejected" and not note.strip():
                st.error("A rejection needs a reason. Write one in the note field.")
            else:
                append_review(
                    {
                        "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
                        "case_id": case_id,
                        "ai_root_cause": res["root_cause"],
                        "expected_fault": case["expected_fault"],
                        "source": res["source"],
                        "confidence": res["confidence"],
                        "action": action,
                        "final_commands": edited.replace("\n", " | "),
                        "reviewer_note": note,
                    },
                    review_log_path,
                )
                st.success("Logged as %s. Nothing was pushed to a device." % action)

# ---------------- dashboard ----------------

with tab_dash:
    st.subheader("Case coverage")
    a, b, c, d = st.columns(4)
    a.metric("Cases", len(cases))
    b.metric("Concept tags", cases["concept_tag"].nunique())
    c.metric("OSI layers", cases["osi_layer"].nunique())
    d.metric("High severity", int((cases["severity"] == "High").sum()))

    g1, g2 = st.columns(2)
    with g1:
        st.write("**Cases by concept**")
        st.bar_chart(cases["concept_tag"].value_counts())
    with g2:
        st.write("**Cases by severity**")
        st.bar_chart(cases["severity"].value_counts())

    st.write("**Cases by OSI layer**")
    st.bar_chart(cases["osi_layer"].value_counts())

    st.divider()
    st.subheader("AI vs human agreement")
    log = load_review_log(review_log_path)
    st.caption("Showing %s" % review_log_path.name)
    if log.empty:
        st.info("No reviews logged yet. Diagnose a case and record a decision.")
    else:
        counts = log["action"].value_counts()
        acc = int(counts.get("Accepted", 0))
        edt = int(counts.get("Edited", 0))
        rej = int(counts.get("Rejected", 0))
        total = acc + edt + rej
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Reviewed", total)
        m2.metric("Accepted", acc)
        m3.metric("Edited", edt)
        m4.metric("Rejected", rej)
        st.metric("Agreement rate", "%.1f%%" % (100.0 * acc / total) if total else "0%")
        st.bar_chart(counts)

        st.write("**Corrections by concept**")
        merged = log.merge(cases[["case_id", "concept_tag"]], on="case_id", how="left")
        bad = merged[merged["action"] != "Accepted"]
        if bad.empty:
            st.write("No corrections recorded.")
        else:
            st.bar_chart(bad["concept_tag"].value_counts())

# ---------------- review log ----------------

with tab_log:
    st.subheader("Review log")
    log = load_review_log(review_log_path)
    if log.empty:
        st.info("Nothing logged yet.")
    else:
        st.dataframe(log)
        st.download_button(
            "Download review_log.csv",
            log.to_csv(index=False).encode("utf-8"),
            file_name="review_log.csv",
            mime="text/csv",
        )
        st.write("**Cases the reviewer had to correct**")
        for _, r in log[log["action"] != "Accepted"].iterrows():
            st.write("**%s** (%s) - %s" % (r["case_id"], r["action"], r["reviewer_note"]))
