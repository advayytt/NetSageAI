# Model audit log

Two review sessions were run. Session A measures the deterministic rule engine with the
model switched off. Session B sends every case to the model regardless of what the rules
found, so the model's own error rate can be counted rather than inferred.

The dataset was extended after Session A. The original 30 cases are mostly malformed
config, which regex handles well, and only NET-007 ever reached the model. Six cases were
added (NET-031 to NET-036) where the configuration is entirely valid and the fault is a
design or ordering mistake: an ACL whose permit shadows its own deny, two equally valid
default routes that break a stateful firewall, a DHCP pool that legally overlaps static
addresses. No rule fires on any of them. Seven of the 36 cases now route to the model,
which is what makes a Session B measurement meaningful.

## Session A - rule engine only

Review session run on 19 August 2026, 15:12 to 17:03. One reviewer worked through all 30
cases in the Streamlit dashboard, one at a time, with the LLM fallback switched off so the
rule engine had to stand on its own. Raw decisions are in `output/review_log.csv`.

### Numbers

| Decision | Count | Share |
|---|---|---|
| Accepted as-is | 23 | 76.7% |
| Edited before approval | 5 | 16.7% |
| Rejected | 2 | 6.7% |

Agreement rate, counting only clean accepts, is 23/30 = 76.7%.

Two other numbers worth recording:

- The rule engine produced a finding on 29 of the 30 cases in scope at the time. NET-007 is
  the only one of those where no regex fired. Across the full 36-case dataset the rules
  still answer 29, and the other 7 go to the model.
- The OSI layer the engine picked matched the lab answer key on 27 of 30 cases
  (`output/ai_results.csv`, `layer_match` column).

Those three numbers do not measure the same thing, which is the point. A rule can fire, land
on the right layer, and still be wrong about what to do. NET-001 below is exactly that.

### Cases the reviewer had to correct

#### NET-001 — Rejected

Symptom: PC1 cannot reach Server1 in VLAN 30.

The engine flagged `GigabitEthernet0/0.10 is administratively down` and proposed
`interface GigabitEthernet0/0.10 / no shutdown`. The evidence line it quoted is real. The
conclusion is not, because the user complaint is about VLAN 30 and the sub-interface it
wants to bring up carries VLAN 10.

Why it happened: `check_interface_down` matches on the string "administratively down" and
never compares the interface it found against the VLAN named in the symptom. Bringing up
Gi0/0.10 would have looked like a successful fix in the dashboard and changed nothing for
the user.

Reviewer action: rejected, re-captured the output, confirmed Gi0/0.30 was the down
sub-interface, applied `no shutdown` there instead.

This is the case we would point at if someone asked why the approval gate exists. Confidence
was 0.95. High confidence and a correctly quoted line of evidence still added up to the
wrong device being touched.

#### NET-007 — Rejected

Symptom: guest Wi-Fi users can reach internal private servers.

No rule fired. The config in the capture is
`10 permit ip 192.168.50.0 0.0.0.255 any`, which is syntactically fine. There is no error
to pattern-match on. The fault is that a guest VLAN should not be permitted to reach
anything internal, and that judgement needs to know what a guest VLAN is for.

Reviewer action: rejected the empty result. With the LLM enabled this case routes to the
model, which is the design intent — regex handles malformed config, the model handles
config that is well-formed and wrong.

#### NET-016 — Edited

The engine spotted that the ACL had no permit for port 21 and proposed adding it. Correct
as far as it goes. Active FTP also uses port 20 for the data channel, and the original ACL
only had 20. The reviewer kept both ports in the final rule rather than swapping one for
the other.

Root of the problem: `check_acl_missing_port` reports a single missing port because that is
all the case text names. It has no model of which ports travel together.

#### NET-021 — Edited

`redistribute eigrp 100` was missing the `subnets` keyword, and the engine caught that. The
reviewer added `metric 20 metric-type 1` because redistribution into OSPF without a seed
metric leaves every external route on the default cost, which would have produced a second
complaint a week later.

Not a wrong answer, an incomplete one.

#### NET-025 — Edited

The engine proposed `ip arp inspection trust` on the uplink, which is right. The reviewer
checked the running config and found DAI was never scoped to VLAN 10 on this switch at all,
so `ip arp inspection vlan 10` went into the fix too.

The engine only ever sees the lines in `show_outputs`. It cannot ask for more.

#### NET-027 — Edited

HSRP hello timers differed (3 on R1, 10 on R2) and the engine flagged it. The reviewer added
`standby 1 preempt`. The ticket says the standby router keeps taking over the active role;
without preempt configured, R1 never takes it back after recovering. Fixing the timers alone
addresses the flapping but not the complaint that was filed.

#### NET-028 — Edited

The engine put `encapsulation dot1Q 20` after the `ip address` line. On some IOS versions
that drops the address. The reviewer reordered it. The reviewer also disagreed with the
layer label: the engine said Layer 2, the answer key says Layer 2/3, and the reviewer sided
with the key since the visible symptom is a routing failure.

### Patterns across the seven corrections

Grouping them by what actually went wrong:

- Two cases (NET-001, NET-025) failed because the engine only reads the text in front of it.
  It has no way to ask for another `show` command, so a capture that is incomplete or points
  at the wrong interface produces a confident wrong answer.
- Three cases (NET-016, NET-021, NET-027) had a correct root cause and an incomplete fix.
  The engine solves the line it matched, not the ticket.
- One case (NET-007) needed judgement about intent rather than pattern matching.
- One case (NET-028) was an ordering problem in generated CLI.

None of the seven were hallucinated interfaces or invented IP addresses. That is a direct
result of the rule engine building its `fix_steps` from values it extracted out of the
capture, plus the prompt instruction to use angle-bracket placeholders for anything unknown.
It is also the failure mode we expect to see first once the LLM path carries more traffic,
so it is worth re-checking this log after any run with `--llm`.

### Safety behaviour observed

`engine.sanitise()` strips `reload`, `erase startup-config`, `write erase`, `format flash`
and `delete flash` from any suggestion before it reaches the UI, and the dashboard shows a
red banner naming what was removed. Nothing was stripped during this session, since none of
the 29 rule-engine answers contained a destructive command. The filter has been tested by
temporarily adding `reload` to a rule's fix steps, and it fires correctly.

The dashboard also refuses to record a rejection without a written reason. Two rejections,
two reasons, both above.

## Session B - model on every case

Run with `python run_batch.py --force-llm`, then reviewed in the dashboard with
**B - Always ask the model** selected in the sidebar. Decisions are written to
`output/review_log_llm.csv`, kept separate from Session A so the two sets of numbers never
mix.

Model: `stealth/ox-alpha` via OpenRouter, reasoning effort low, temperature 0.1.

### Numbers

| Decision | Count | Share |
|---|---|---|
| Accepted as-is | TODO | TODO |
| Edited before approval | TODO | TODO |
| Rejected | TODO | TODO |

### Cases where the model needed correction

At least five are required. The seven cases with no rule coverage are the place to look,
because on those the model has no deterministic hint to lean on:

| Case | Fault type | Why regex cannot reach it |
|---|---|---|
| NET-007 | Overly permissive guest ACL | The permit statement is valid |
| NET-031 | ACL entry ordering | Both statements are valid, only the order is wrong |
| NET-032 | Two equal cost default routes | Each route is individually correct |
| NET-033 | DHCP pool overlaps static addresses | The pool definition is legal |
| NET-034 | STP root elected on an access switch | Default priority everywhere is valid config |
| NET-035 | Static NAT with no inbound filter | The NAT statement is correct |
| NET-036 | VTY access-class permits any source | The ACL is syntactically fine |

TODO - write up each correction using the Session A entries above as the pattern: what the
model said, what was wrong with it, why it went wrong, and what the reviewer changed.

### Model against rule engine

`output/ai_results_llm.csv` holds both answers side by side in `ai_root_cause` and
`rule_root_cause`, so the disagreements can be pulled out directly:

```
python -c "import pandas as pd; d=pd.read_csv('output/ai_results_llm.csv'); print(d[d.ai_root_cause.str.lower().str[:25] != d.rule_root_cause.str.lower().str[:25]][['case_id','ai_root_cause','rule_root_cause']].to_string())"
```

TODO - summarise which half was right in each disagreement.

## Known limits

- Session A measures the rule engine, not the model. The two should not be quoted as a
  single number, and the 76.7% figure belongs to Session A alone.
- One reviewer, no second opinion. Agreement is measured against one person's judgement plus
  the answer key in `cases.csv`.
- 30 cases is the assignment minimum and it is small. NET-024 (VTP domain differing only by
  case) is the sort of thing a single extra case would not have caught, and there are
  probably more of those.
