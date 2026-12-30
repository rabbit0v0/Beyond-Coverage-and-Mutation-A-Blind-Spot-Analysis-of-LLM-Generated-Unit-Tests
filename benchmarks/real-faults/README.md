# Real-Fault Benchmark (RQ5)

RQ5 asks whether feedback on unmet obligations helps a model expose real faults.
This folder lists the faults it uses. They come from two public collections,
[Defects4J](https://github.com/rjust/defects4j) v3.0.1 and
[GrowingBugs](https://github.com/liuhuigmail/GrowingBugRepository) (commit
`f198b74b03c1a12b4acd842a7d6568fe5efdbf9a`). No project source is redistributed
here. Check out each fault with the tools of its collection.

## Selection

| Step | Defects4J | GrowingBugs |
| --- | ---: | ---: |
| Active faults | 854 | 2,067 |
| Left after dropping Defects4J duplicates and projects without a GitHub repository | 854 | 856 |
| Eligible | 331 | 299 |
| Fix in blind-spot-related code (listed here) | 74 | 65 |
| Built in our environment and used in RQ5 | 74 | 62 |

A fault is **eligible** if its developer fix changes one non-private method and
keeps the signature, and if that method has at least one BVA or CFA obligation.
The last condition removes 48 Defects4J and 38 GrowingBugs faults.

A fix is in **blind-spot-related code** if a changed line, in the fixed or the
buggy version, lies in one of these regions of the method:

| `blind_spot_regions` value | Region |
| --- | --- |
| `guard_condition` | An `if` or ternary condition that checks a parameter for null or emptiness, or compares it (or its length or size) with zero or a negative literal |
| `guard_body` | The branch such a condition controls for that value |
| `catch_block` | A `catch` clause |
| `default_block` | A `default` group of a `switch` |
| `throw_path` | A `throw` statement, or a short `if` block that ends in one |

Selection reads only the developer patch and the source code. It was fixed
before any test was generated.

## Files

- [`manifests/defects4j.jsonl`](manifests/defects4j.jsonl): 74 faults
- [`manifests/growingbugs.jsonl`](manifests/growingbugs.jsonl): 65 faults

Each line gives the fault's project and bug id, fixed revision, focal method,
patched lines (in the fixed version), regions, obligation counts and the
collection's fault-triggering tests. `java` is the Java version used in the
study, and `used_in_study` is `false` for the three GrowingBugs faults that did
not build. Some bug ids occur in both collections and refer to different faults,
so identify a fault by `benchmark` and `case_id`.

## Regenerate the Lists

Install `requirements.txt` and set up both collections. Defects4J must be
initialized so that its project repositories are available. The scripts look in
`~/defects4j` and `~/GrowingBugRepository`; set `DEFECTS4J_HOME` and
`GROWINGBUGS_HOME` to use other locations. The Defects4J step also needs `git`
and `svn`, and the GrowingBugs step downloads single source files from GitHub.

```bash
python scripts/select_real_fault_cases.py      # eligible Defects4J faults
python scripts/label_fault_location.py         # those in blind-spot-related code
python scripts/select_growingbugs_cases.py     # both steps for GrowingBugs
```

Results are written to `evaluation-output/real-faults/`. The `selected_cases.jsonl`
files contain the same faults as the manifests, with the raw selection fields.

## Prompts

| Round | Template |
| --- | --- |
| Zero-shot tests | [`real_fault_zero_shot.txt`](../../prompts/real_fault_zero_shot.txt) |
| Coverage feedback (refinement and further coverage) | [`real_fault_coverage_feedback.txt`](../../prompts/real_fault_coverage_feedback.txt) |
| Blind-spot feedback | [`real_fault_blind_spot_feedback.txt`](../../prompts/real_fault_blind_spot_feedback.txt) |
| PIT feedback | [`real_fault_pit_feedback.txt`](../../prompts/real_fault_pit_feedback.txt) |
| Repair after a zero-shot round | [`real_fault_zero_shot_repair.txt`](../../prompts/real_fault_zero_shot_repair.txt) |
| Repair after a feedback round | [`real_fault_repair.txt`](../../prompts/real_fault_repair.txt) |

The three feedback templates differ only in the paragraph that introduces the
feedback and in the word used for its items. In the refinement round, only one
test class exists, so the text refers to it in the singular. Example items:

```text
- Lines 29-32 of the FUT (`} catch (IllegalArgumentException e) {`): not executed by any existing test.
- Line 42 of the FUT (`while ((length = read(buf)) >= 0) {`): mutant "changed conditional boundary": executed, but no existing test fails.
- If condition `if (hasHitEOF) {` (line 2 of the FUT): executed, but no existing test fails if this condition is replaced by `false`.
- Parameter `width` (int): no test passes a negative value.
```

These are, in order, a coverage item, a PIT item, a CFA obligation and a BVA
obligation.
