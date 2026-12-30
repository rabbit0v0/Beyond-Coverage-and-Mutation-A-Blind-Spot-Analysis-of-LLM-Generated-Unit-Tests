#!/usr/bin/env python3
"""Location-based fault label: does the developer fix touch a blind-spot region of the FUT?

A changed line (buggy side for lines the fix removes, fixed side for lines it adds) is in a region if it
  guard_condition   is the condition of an if / ternary that checks a FUT parameter for null,
                    emptiness (p.isEmpty(), p.length()/size() vs 0/1, "".equals(p)) or compares the
                    parameter (or its length/size) with 0 or a negative literal  -> the handler itself
  guard_body        lies inside the branch controlled by such a condition      -> code run only for that value
  catch_block       lies inside a catch clause (or is the catch clause)
  default_block     lies inside a switch default group (or is the label)
  throw_path        is a throw statement, or lies in a block that ends in a throw
Both the fixed and the buggy version are parsed with tree-sitter. Run select_real_fault_cases.py
first. Writes the labels, the selected cases and a summary to evaluation-output/real-faults/defects4j/.

  python scripts/label_fault_location.py
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

import select_real_fault_cases as sel

DOCS = sel.OUT
D4J = sel.PROJECTS
COND_TYPES = {'if_statement', 'ternary_expression'}
LEN = r'(?:\s*\.\s*(?:length\s*\(\s*\)|length\b|size\s*\(\s*\)))?'


CMP = r'(?:<=|>=|==|!=|<(?!<)|>(?!>))'
SPECIAL_NUM = r'(?:-\s*\d+|0)(?![.\w])'


def param_names(sig):
    inside = sig[sig.index('(') + 1: sig.rindex(')')]
    inside = re.sub(r'<[^<>]*>', '', re.sub(r'<[^<>]*>', '', inside))
    names = []
    for part in inside.split(','):
        toks = re.findall(r'[A-Za-z_$][\w$]*', re.sub(r'@\w+(\([^)]*\))?', '', part))
        if toks:
            names.append(toks[-1])
    return names


def guards(line, p):
    p = re.escape(p)
    ref = rf'\b{p}\b(?:\s*\.\s*(?:length\s*\(\s*\)|length\b|size\s*\(\s*\)))?'
    out = set()
    if re.search(rf'\b{p}\s*[!=]=\s*null\b|\bnull\s*[!=]=\s*{p}\b|'
                 rf'(?:requireNonNull|notNull|isNull|nonNull|checkNotNull)\s*\(\s*{p}\b', line):
        out.add('null_guard')
    if re.search(rf'\b{p}\s*\.\s*isEmpty\s*\(|\b{p}\s*\.\s*(?:length\s*\(\s*\)|length\b|size\s*\(\s*\))\s*{CMP}\s*[01]\b|'
                 rf'\b{p}\s*\.\s*equals\s*\(\s*""\s*\)|""\s*\.\s*equals\s*\(\s*{p}\s*\)|'
                 rf'(?:isEmpty|isBlank|isNotEmpty|isNotBlank|hasLength|hasText)\s*\(\s*{p}\b', line):
        out.add('empty_guard')
    if re.search(rf'{ref}\s*{CMP}\s*{SPECIAL_NUM}|(?<![\w.]){SPECIAL_NUM}\s*{CMP}\s*{ref}', line):
        out.add('sign_guard')
    return out


def polarity(cond, p):
    """Which branch runs when parameter p has the special value: {'consequence'}, {'alternative'} or both."""
    p = re.escape(p)
    true_pats = [rf'\b{p}\s*==\s*null\b', rf'\bnull\s*==\s*{p}\b', rf'(?<!!)\b{p}\s*\.\s*isEmpty\s*\(',
                 rf'(?<!!)\b(?:isEmpty|isBlank)\s*\(\s*{p}\b', rf'(?<!!)""\s*\.\s*equals\s*\(\s*{p}\b',
                 rf'\b{p}{LEN}\s*(?:==\s*0|<\s*[01]|<=\s*0|==\s*-\s*\d)(?![.\w])']
    false_pats = [rf'\b{p}\s*!=\s*null\b', rf'\bnull\s*!=\s*{p}\b', rf'!\s*{p}\s*\.\s*isEmpty\s*\(',
                  rf'!\s*(?:isEmpty|isBlank)\s*\(\s*{p}\b', rf'(?:isNotEmpty|isNotBlank|hasLength|hasText)\s*\(\s*{p}\b',
                  rf'\b{p}{LEN}\s*(?:!=\s*0|>\s*0|>=\s*[01]|>\s*-\s*1)(?![.\w])']
    out = set()
    if any(re.search(x, cond) for x in true_pats):
        out.add('consequence')
    if any(re.search(x, cond) for x in false_pats):
        out.add('alternative')
    return out


def side_lines(case):
    """Changed lines per side: {'fixed': [n...], 'buggy': [n...]}. D4J patch: '-' fixed, '+' buggy."""
    text = (D4J / case['project'] / 'patches' / f"{case['bug_id']}.src.patch").read_text(errors='replace')
    out, old, new = {'fixed': [], 'buggy': []}, None, None
    for line in text.splitlines():
        if line.startswith('@@'):
            g = re.match(r'@@ -(\d+)(?:,\d+)? \+(\d+)', line)
            old, new = int(g.group(1)), int(g.group(2))
            continue
        if old is None or line.startswith(('---', '+++', '\\')):
            continue
        if line.startswith('-'):
            out['fixed'].append(old); old += 1
        elif line.startswith('+'):
            out['buggy'].append(new); new += 1
        else:
            old += 1; new += 1
    return out


def method_at(source, line, name):
    ms = [m for m in sel.methods(source) if m['name'] == name and m['start'] <= line <= m['end']]
    return min(ms, key=lambda m: m['end'] - m['start']) if ms else None


def regions(source, fut, names):
    """[(kind, first_line, last_line)] for blind-spot regions inside the FUT node."""
    text = source.encode('utf-8', errors='replace')
    blank = sel.blank_comments(source).encode('utf-8', errors='replace')
    out = []
    for n in sel.walk(fut['node']):
        a, b = n.start_point[0] + 1, n.end_point[0] + 1
        if n.type == 'catch_clause':
            out.append(('catch_block', a, b))
        elif n.type in ('switch_block_statement_group', 'switch_rule') and any(
                c.type == 'switch_label' and c.text.decode().strip().startswith('default') for c in n.children):
            out.append(('default_block', a, b))
        elif n.type == 'throw_statement':
            out.append(('throw_path', a, b))
        elif (n.type == 'block' and n.parent is not None and n.parent.type == 'if_statement'
              and n.named_children and n.named_children[-1].type == 'throw_statement' and len(n.named_children) <= 5):
            out.append(('throw_path', a, b))
        if n.type in COND_TYPES:
            cond = n.child_by_field_name('condition')
            if cond is None:
                continue
            ctext = blank[cond.start_byte:cond.end_byte].decode('utf-8', 'replace')
            hit = [p for p in names if guards(ctext, p)]
            if hit:
                out.append(('guard_condition', cond.start_point[0] + 1, cond.end_point[0] + 1))
                for field in set().union(*(polarity(ctext, p) for p in hit)):
                    br = n.child_by_field_name(field)
                    if br is not None:
                        out.append(('guard_body', br.start_point[0] + 1, br.end_point[0] + 1))
    return out


def buggy_source(case, bug):
    rev = bug['revision.id.buggy']
    if case['project'] == 'Chart':
        return sel.svn_show(case['project'], rev, case['file'])
    return sel.git_show(case['project'], rev, case['file'])


def label(case, bug):
    names = param_names(case['fut_signature'])
    changed = side_lines(case)
    found, evidence = set(), []
    for side, src in (('fixed', sel.fixed_source(case['project'], bug, case['file'])),
                      ('buggy', buggy_source(case, bug))):
        if not src or not changed[side]:
            continue
        lines = src.splitlines()
        anchor = changed[side][0]
        fut = (method_at(src, case['fut_lines'][0], case['fut_name']) if side == 'fixed'
               else method_at(src, anchor, case['fut_name']))
        if fut is None:
            continue
        regs = regions(src, fut, names)
        for n in changed[side]:
            if not (fut['start'] <= n <= fut['end']) or lines[n - 1].strip() in ('', '{', '}', '};', '} else {'):
                continue
            kinds = {k for k, a, b in regs if a <= n <= b}
            # A block region counts only for its inner lines (not the closing brace line of an earlier block).
            if kinds:
                found |= kinds
                evidence.append({'side': side, 'line': n, 'text': lines[n - 1].strip()[:150], 'regions': sorted(kinds)})
    return {'case_id': case['case_id'], 'regions': sorted(found), 'in_blindspot_region': bool(found),
            'evidence': evidence}


def main():
    pool = [json.loads(l) for l in (DOCS / 'candidate_pool.jsonl').open()]
    eligible = [r for r in pool if r['eligible']]
    bugs = {p: {b['bug.id']: b for b in sel.read_bugs(p)} for p in {r['project'] for r in eligible}}
    rows = [label(r, bugs[r['project']][str(r['bug_id'])]) for r in sorted(eligible, key=lambda r: r['case_id'])]
    with (DOCS / 'fault_location_labels.jsonl').open('w') as fh:
        for x in rows:
            fh.write(json.dumps(x, sort_keys=True) + '\n')
    sel_ids = {x['case_id'] for x in rows if x['in_blindspot_region']}
    path = DOCS / 'selected_cases.jsonl'
    with path.open('w') as fh:
        for r in sorted(eligible, key=lambda r: r['case_id']):
            if r['case_id'] in sel_ids:
                fh.write(json.dumps(r, sort_keys=True) + '\n')
    (DOCS / 'selected_cases.sha256').write_text(hashlib.sha256(path.read_bytes()).hexdigest() + '\n')
    hit = [x for x in rows if x['in_blindspot_region']]
    summary = {'eligible': len(rows), 'in_blindspot_region': len(hit),
               'by_region': Counter(k for x in hit for k in x['regions'])}
    (DOCS / 'fault_location_summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
