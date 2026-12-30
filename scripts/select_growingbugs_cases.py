#!/usr/bin/env python3
"""Apply the Defects4J selection rules to GrowingBugs (RQ5).

1. Take the active GrowingBugs bugs and drop those that duplicate a Defects4J v3.0.1 bug: same fixed
   revision, same issue id, or the same changed lines in the source patch.
2. Keep the eligible ones (select_real_fault_cases.analyze_bug).
3. Keep those whose fix lies in blind-spot-related code (label_fault_location).

Sources are read from each project's GitHub repository and cached, so no project clones are needed.
Requires checkouts of Defects4J (DEFECTS4J_HOME, default ~/defects4j) and GrowingBugRepository
(GROWINGBUGS_HOME, default ~/GrowingBugRepository).

  python scripts/select_growingbugs_cases.py    # writes evaluation-output/real-faults/growingbugs/
"""
from __future__ import annotations

import concurrent.futures
import csv
import hashlib
import json
import os
import re
import subprocess
import urllib.request
from collections import Counter
from pathlib import Path

import select_real_fault_cases as sel
import label_fault_location as lab

ROOT = Path(__file__).resolve().parents[1]
GB = Path(os.environ.get('GROWINGBUGS_HOME', Path.home() / 'GrowingBugRepository'))
GB_PROJECTS = GB / 'framework/projects'
D4J_PROJECTS = sel.D4J / 'framework/projects'
OUT = ROOT / 'evaluation-output/real-faults/growingbugs'
CACHE = ROOT / '.cache/growingbugs-src'


def project_info():
    info = {}
    for line in (GB / 'framework/bug-mining/bug_mining_projects_info.txt').read_text().splitlines():
        f = line.split('\t')
        if len(f) >= 3 and 'github.com' in f[2]:
            m = re.search(r'github\.com[/:]([^/]+)/([^/.]+?)(?:\.git)?/?$', f[2].strip())
            if m:
                info[f[0]] = {'repo_name': f[1], 'url': f[2].strip(), 'github': f'{m.group(1)}/{m.group(2)}',
                              'subproject': (f[6].strip() if len(f) > 6 else '.') or '.'}
    return info


INFO = project_info()


def raw(project, rev, path):
    key = CACHE / project / rev / path
    if key.exists():
        return key.read_bytes().decode('utf-8', errors='replace') or None
    gh = INFO.get(project, {}).get('github')
    text = ''
    if gh:
        try:
            with urllib.request.urlopen(f'https://raw.githubusercontent.com/{gh}/{rev}/{path}', timeout=60) as r:
                text = r.read().decode('utf-8', errors='replace')
        except Exception:
            text = ''
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_bytes(text.encode('utf-8'))
    return text or None


def patch_body(path):
    lines = [l[1:].strip() for l in path.read_text(errors='replace').splitlines()
             if l[:1] in '+-' and not l.startswith(('+++', '---'))]
    return hashlib.sha1('\n'.join(x for x in lines if x).encode()).hexdigest()


def d4j_keys():
    revs, reports, patches = set(), set(), set()
    for p in D4J_PROJECTS.iterdir():
        f = p / 'active-bugs.csv'
        if not f.exists():
            continue
        for r in csv.DictReader(f.open()):
            revs.add(r['revision.id.fixed'])
            if r.get('report.id') not in (None, '', 'NA'):
                reports.add(r['report.id'].upper())
            pf = p / 'patches' / f"{r['bug.id']}.src.patch"
            if pf.exists():
                patches.add(patch_body(pf))
    return revs, reports, patches


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    sel.PROJECTS = GB_PROJECTS                      # read_bugs, patches, trigger tests
    lab.D4J = GB_PROJECTS                           # side_lines reads the patch from here
    sel.fixed_source = lambda project, bug, path: raw(project, bug['revision.id.fixed'], path)
    lab.buggy_source = lambda case, bug: raw(case['project'], bug['revision.id.buggy'], case['file'])
    revs, reports, patches = d4j_keys()

    todo, dropped = [], Counter()
    for p in sorted(x for x in GB_PROJECTS.iterdir() if (x / 'active-bugs.csv').exists()):
        for bug in sel.read_bugs(p.name):
            pf = p / 'patches' / f"{bug['bug.id']}.src.patch"
            if bug['revision.id.fixed'] in revs:
                dropped['dup_d4j_revision'] += 1
            elif (bug.get('report.id') or '').upper() in reports:
                dropped['dup_d4j_issue'] += 1
            elif pf.exists() and patch_body(pf) in patches:
                dropped['dup_d4j_patch'] += 1
            elif not pf.exists():
                dropped['no_src_patch'] += 1
            elif p.name not in INFO:
                dropped['no_github_repo'] += 1
            else:
                todo.append((p.name, bug))

    def one(t):
        project, bug = t
        try:
            r = sel.analyze_bug(project, bug)
        except Exception as e:
            r = {'project': project, 'bug_id': int(bug['bug.id']), 'case_id': f"{project}-{bug['bug.id']}",
                 'eligible': False, 'reason': f'analysis_error: {type(e).__name__}: {e}'[:300]}
        r.update({'benchmark': 'growingbugs', 'subproject': INFO[project]['subproject'],
                  'revision_buggy': bug['revision.id.buggy']})
        return r

    with concurrent.futures.ThreadPoolExecutor(16) as pool:
        rows = list(pool.map(one, todo))
    with (OUT / 'candidate_pool.jsonl').open('w') as fh:
        for r in sorted(rows, key=lambda r: r['case_id']):
            fh.write(json.dumps(r, sort_keys=True) + '\n')

    eligible = [r for r in rows if r['eligible']]
    bugs = {p: {b['bug.id']: b for b in sel.read_bugs(p)} for p in {r['project'] for r in eligible}}
    with concurrent.futures.ThreadPoolExecutor(16) as pool:
        labels = list(pool.map(lambda r: lab.label(r, bugs[r['project']][str(r['bug_id'])]),
                               sorted(eligible, key=lambda r: r['case_id'])))
    with (OUT / 'fault_location_labels.jsonl').open('w') as fh:
        for x in labels:
            fh.write(json.dumps(x, sort_keys=True) + '\n')
    hit = {x['case_id'] for x in labels if x['in_blindspot_region']}
    path = OUT / 'selected_cases.jsonl'
    with path.open('w') as fh:
        for r in sorted(eligible, key=lambda r: r['case_id']):
            if r['case_id'] in hit:
                fh.write(json.dumps(r, sort_keys=True) + '\n')
    (OUT / 'selected_cases.sha256').write_text(hashlib.sha256(path.read_bytes()).hexdigest() + '\n')
    commit = subprocess.run(['git', '-C', str(GB), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    summary = {
        'growingbugs_commit': commit,
        'active_bugs': len(todo) + sum(dropped.values()), 'dropped_before_analysis': dict(dropped),
        'analyzed': len(rows), 'reasons': Counter(r['reason'] or 'eligible' for r in rows).most_common(),
        'eligible': len(eligible), 'in_blindspot_region': len(hit),
        'by_region': Counter(k for x in labels if x['in_blindspot_region'] for k in x['regions']),
        'location_cases_by_project': Counter(r['project'] for r in eligible if r['case_id'] in hit).most_common(),
        'location_cases_with_subproject': sum(r['subproject'] != '.' for r in eligible if r['case_id'] in hit),
    }
    (OUT / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
