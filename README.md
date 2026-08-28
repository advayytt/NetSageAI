# NetSage AI

A troubleshooting assistant for Cisco-style lab networks. You give it a symptom, a topology
note and the output of a few `show` commands. It tells you the likely root cause, which OSI
layer it sits at, the line of output that made it think so, one command to confirm before
you touch anything, and the CLI to fix it. A human has to approve, edit or reject every
answer before it counts as done.

Built for Project 2, Applied AI + Network Troubleshooting.

## Why it is built this way

The obvious version of this project is a prompt wrapper: paste the case into a model, print
whatever comes back. We did not do that, for two reasons.

Most lab faults are not subtle. `administratively down` is in the output or it is not.
A regex catches that every single time and costs nothing, while a model will occasionally
decide the real problem is something more interesting. Running the numbers on our own
dataset, deterministic rules answer 29 of the 36 cases.

The other seven are what justify the model. NET-007 is a guest Wi-Fi ACL that parses
perfectly and is simply too permissive, and NET-031 to NET-036 are the same shape: an ACL
whose entries are in the wrong order, two default routes that are both valid, a DHCP pool
that legally overlaps static addresses. Every line of that config is well formed. There is
no error string to match on. That is the split: regex for config that is malformed, the
model for config that is well-formed and wrong.

So the engine runs the rule checker first. If the best rule clears the confidence floor in
`config/system_config.json`, that answer is used and no API call happens. Below the floor,
or when nothing matched, the case goes to the model with the rule findings attached as a
hint rather than as truth.

## Running it

```bash
pip install -r requirements.txt
streamlit run src/app.py
```

That is enough to demo everything. The LLM fallback is off by default, so no API key is
needed to browse cases, run diagnoses, or record reviews.

To turn the model path on, set a key and tick the sidebar checkbox:

```bash
export NETSAGE_API_KEY=sk-...
```

`config/system_config.json` points at the OpenAI chat completions endpoint by default. It is
just a base URL, so Groq, OpenRouter or a local Ollama server work by changing that one
field and the model name.

Two things run outside the UI:

```bash
python src/checker.py     # every case through the rule engine, one line each
python run_batch.py       # all 30 cases -> output/ai_results.csv
python run_batch.py --llm # same, with the model handling low confidence cases
python run_batch.py --force-llm  # every case to the model -> output/ai_results_llm.csv
```

## Two review sessions

The dashboard has a session selector in the sidebar, because the rule engine and the model
have to be measured separately.

**Session A, rule engine only.** The model never runs. This measures the 28 deterministic
rules over the original 30 cases and is where the 76.7% agreement figure comes from. Decisions go to
`output/review_log.csv`.

**Session B, always ask the model.** Every case goes to the model regardless of what the
rules found, including the 29 the rules already answer. Seven cases reach the model even
without forcing, so this is how the model gets measured across the whole dataset rather
than on a handful. Decisions go to
`output/review_log_llm.csv`, kept separate so the two sets of numbers never mix.

## Layout

```
data/cases.csv              36 lab cases with symptom, topology, show output,
                            expected fault, OSI layer, concept tag, severity
prompts/diagnose_prompt.md  system prompt, JSON schema, three worked examples
prompts/verify_prompt.md    post-fix verification prompt
src/checker.py              28 deterministic rules, no model involved
src/engine.py               routing, prompt assembly, JSON parsing, command filter
src/app.py                  Streamlit dashboard
run_batch.py                batch runner
config/system_config.json   model, thresholds, paths
output/ai_results.csv       last batch run
output/ai_results_llm.csv   batch run with --force-llm
output/review_log.csv       session A decisions, 30 rows
output/review_log_llm.csv   session B decisions
docs/model_audit_log.md     the Responsible AI writeup, 7 corrected cases
docs/checker_sample_output.txt
docs/NetSage_Demo_Script.pdf
```

## The rule checker

`src/checker.py` holds 28 checks, each a small function that takes the show output (and the
topology note, where it needs the context) and returns a finding or `None`. There is no
inheritance and no plugin registry. Adding a rule means writing a function and putting its
name in `SINGLE_ARG_RULES` or `TWO_ARG_RULES`.

Every finding carries the exact line it matched on. That is the part that matters during
review, because a reviewer reading `IF_ADMIN_DOWN` learns nothing, and a reviewer reading
`GigabitEthernet0/0.10 is administratively down` can tell within a second whether the rule
looked at the right interface. On NET-001 it had not, and that is how the reviewer caught it.

Two checks do real work rather than string matching. `check_gateway_outside_subnet` builds
the host network with `ipaddress` and tests whether the gateway falls inside it, which is
how NET-020 gets caught (10.1.1.50/28 puts the host in 10.1.1.48/28, and the gateway at
10.1.1.30 is not in that range). `check_vtp_domain` compares domain names case-sensitively
first, because IOS does, and NET-024 is `CORP` against `corp`.

## The approval gate

Nothing in this project connects to a device. `Approve` writes a row to
`output/review_log.csv` and stops there. That is deliberate for a lab, but the ordering is
the point regardless of what sits at the other end: diagnose, show the evidence, let a
person read it, then act.

Three things the gate does:

`engine.sanitise()` drops `reload`, `erase startup-config`, `write erase`, `format flash` and
`delete flash` from any suggestion, whether it came from a rule or from the model, and the UI
names what it removed.

The proposed CLI lands in an editable text box, not a read-only block. Five of the thirty
reviews were edits, and they were edits of the kind you cannot get by choosing between preset
options: reordering two lines on NET-028, adding `standby 1 preempt` on NET-027.

A rejection will not save without a written reason.

## Results

| | |
|---|---|
| Cases | 36 |
| Answered by rules alone | 29 |
| Routed to the model | 7 |
| OSI layer matching the answer key (rule engine) | 27 |
| Accepted by the reviewer | 23 (76.7%) |
| Edited | 5 |
| Rejected | 2 |

`docs/model_audit_log.md` goes through all seven corrections with the reason each one
happened. The short version: two failed because the engine only reads the capture it is
handed and cannot ask for more, three had a correct root cause with an incomplete fix, one
needed judgement instead of pattern matching, and one was a CLI ordering mistake.

## What it does not do

It reads a text capture. It cannot log into a switch, cannot request a different `show`
command, and cannot tell a stale capture from a fresh one. NET-001 is the failure that
follows from that, and no amount of extra rules fixes it.

The 76.7% agreement figure comes from one reviewer against an answer key that our own team
wrote, over the first 30 cases. It says the system is useful. It does not say it is accurate in any way that
would survive a bigger dataset.
