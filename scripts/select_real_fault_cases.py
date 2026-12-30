#!/usr/bin/env python3
"""Select the Defects4J faults that are eligible for the real-fault study (RQ5).

A fault is eligible if its developer fix changes one non-private method, keeps that method's
signature, and the method has at least one BVA or CFA obligation. Only the developer patch and the
fixed source are read. No generated test or model output is used.

Requires an initialized Defects4J v3.0.1 checkout (default ~/defects4j, or set DEFECTS4J_HOME).

  python scripts/select_real_fault_cases.py      # writes evaluation-output/real-faults/defects4j/
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import analyze_java_blindspots as ab  # noqa: E402
from tree_sitter_language_pack import get_parser  # noqa: E402
from tree_sitter_language_pack.options import PackConfig  # noqa: E402

D4J = Path(os.environ.get('DEFECTS4J_HOME', Path.home() / 'defects4j'))
PROJECTS = D4J / 'framework/projects'
REPOS = D4J / 'project_repos'
OUT = ROOT / 'evaluation-output/real-faults/defects4j'
REPO_NAMES = {
    'Chart': 'jfreechart', 'Cli': 'commons-cli', 'Closure': 'closure-compiler', 'Codec': 'commons-codec',
    'Collections': 'commons-collections', 'Compress': 'commons-compress', 'Csv': 'commons-csv', 'Gson': 'gson',
    'JacksonCore': 'jackson-core', 'JacksonDatabind': 'jackson-databind', 'JacksonXml': 'jackson-dataformat-xml',
    'Jsoup': 'jsoup', 'JxPath': 'commons-jxpath', 'Lang': 'commons-lang', 'Math': 'commons-math',
    'Mockito': 'mockito', 'Time': 'joda-time',
}
CFA_CONSTRUCTS = ('catch', 'default', 'exception_path')
METHOD_TYPES = ('method_declaration', 'constructor_declaration', 'compact_constructor_declaration')
NAMED_TYPES = ('class_declaration', 'enum_declaration', 'interface_declaration', 'record_declaration')


def _replace_source_constants(argument, constants):
    """ab.replace_source_constants with literal substitution (the original crashes on backslashes)."""
    placeholders = []

    def keep(match):
        placeholders.append(match.group(0))
        return f'__STRING_LITERAL_{len(placeholders) - 1}__'

    resolved = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', keep, argument)
    for name, value in sorted(constants.items(), key=lambda item: len(item[0]), reverse=True):
        resolved = re.sub(rf'(?<![\w.]){re.escape(name)}(?![\w.])', lambda _m, v=value: v, resolved)
    for index, literal in enumerate(placeholders):
        resolved = resolved.replace(f'__STRING_LITERAL_{index}__', literal)
    return resolved


ab.replace_source_constants = _replace_source_constants
ab.configure(PackConfig(cache_dir=str(ab.PARSER_CACHE)))
PARSER = get_parser('java')


# ------------------------------------------------------------------ patch and source access

def read_bugs(project):
    deprecated = set()
    dep = PROJECTS / project / 'deprecated-bugs.csv'
    if dep.exists():
        with dep.open() as fh:
            deprecated = {r['bug.id'] for r in csv.DictReader(fh)}
    with (PROJECTS / project / 'active-bugs.csv').open() as fh:
        return [r for r in csv.DictReader(fh) if r['bug.id'] not in deprecated]


def parse_patch(text):
    """Return {path: [fixed-side line numbers touched]}. D4J patches map fixed -> buggy,
    so the '-' side is the fixed file. Pure insertions anchor to the neighbouring fixed lines."""
    touched, path, old = defaultdict(set), None, None
    for line in text.splitlines():
        if line.startswith('--- '):
            p = line[4:].split('\t')[0].strip()
            path = None if p == '/dev/null' else re.sub(r'^a/', '', p)
        elif line.startswith('+++ '):
            if path is None:
                path = re.sub(r'^b/', '', line[4:].split('\t')[0].strip())
        elif line.startswith('@@'):
            old = int(re.match(r'@@ -(\d+)', line).group(1))
        elif old is None or path is None:
            continue
        elif line.startswith('-'):
            touched[path].add(old)
            old += 1
        elif line.startswith('+'):
            touched[path].update({max(old - 1, 1), old})
        elif not line.startswith('\\'):
            old += 1
    return {p: sorted(v) for p, v in touched.items()}


def git_show(project, rev, path):
    repo = REPOS / f'{REPO_NAMES[project]}.git'
    res = subprocess.run(['git', '--git-dir', str(repo), 'show', f'{rev}:{path}'],
                         capture_output=True, text=True, errors='replace')
    if res.returncode == 0:
        return res.stdout
    # Some revisions keep the project in a subfolder (e.g. Joda-Time's JodaTime/); D4J checks out that folder.
    tree = subprocess.run(['git', '--git-dir', str(repo), 'ls-tree', '-r', '--name-only', rev],
                          capture_output=True, text=True).stdout.splitlines()
    hits = [f for f in tree if f.endswith('/' + path)]
    if len(hits) == 1:
        return git_show(project, rev, hits[0])
    return None


def svn_show(project, rev, path):
    repo = REPOS / REPO_NAMES[project] / 'trunk'
    res = subprocess.run(['svn', 'cat', '-r', rev, f'file://{repo}/{path}'],
                         capture_output=True, text=True, errors='replace')
    return res.stdout if res.returncode == 0 else None


def fixed_source(project, bug, path):
    rev = bug['revision.id.fixed']
    return svn_show(project, rev, path) if project == 'Chart' else git_show(project, rev, path)


# ------------------------------------------------------------------ method mapping

def walk(node):
    yield node
    for child in node.children:
        yield from walk(child)


def methods(source):
    root = PARSER.parse(source.encode('utf-8', errors='replace')).root_node
    out = []
    for node in walk(root):
        if node.type not in METHOD_TYPES:
            continue
        name = node.child_by_field_name('name')
        body = node.child_by_field_name('body')
        owner, chain, anonymous = node.parent, [], False
        while owner is not None:
            if owner.type in NAMED_TYPES:
                n = owner.child_by_field_name('name')
                chain.append(n.text.decode() if n else '?')
            elif owner.type in ('object_creation_expression', 'lambda_expression', 'block'):
                if owner.type == 'object_creation_expression':
                    anonymous = True
                if owner.type == 'block' and not chain:
                    anonymous = True  # local class inside a method body
            owner = owner.parent
        mods = next((c for c in node.children if c.type == 'modifiers'), None)
        mod_text = mods.text.decode() if mods else ''
        out.append({
            'node': node, 'name': name.text.decode() if name else None,
            'start': node.start_point[0] + 1, 'end': node.end_point[0] + 1,
            'body_start': body.start_point[0] + 1 if body else None,
            'kind': node.type, 'classes': list(reversed(chain)), 'anonymous': anonymous,
            'modifiers': re.sub(r'@\w+(?:\([^)]*\))?', '', mod_text).split(),
            'has_body': body is not None,
        })
    return out


def innermost(ms, line):
    hits = [m for m in ms if m['start'] <= line <= m['end']]
    return min(hits, key=lambda m: m['end'] - m['start']) if hits else None


def signature_of(m, source):
    """'public static int f(int x)' style: modifiers (no annotations) + header up to the body."""
    node = m['node']
    lines = source.encode('utf-8', errors='replace')
    end = node.child_by_field_name('body').start_byte if m['has_body'] else node.end_byte
    header = lines[node.start_byte:end].decode('utf-8', errors='replace')
    header = re.sub(r'/\*.*?\*/|//[^\n]*', ' ', header, flags=re.S)
    header = re.sub(r'@\w+(?:\.\w+)*(?:\([^)]*\))?', ' ', header)
    header = re.sub(r'\bthrows\b.*$', '', ' '.join(header.split()), flags=re.S)
    return header.strip()


def blank_comments(source):
    """Replace comment text with spaces (newlines kept) so name-based lookup ignores Javadoc mentions."""
    data = bytearray(source.encode('utf-8', errors='replace'))
    root = PARSER.parse(bytes(data)).root_node
    for node in walk(root):
        if node.type in ('line_comment', 'block_comment', 'comment'):
            for i in range(node.start_byte, node.end_byte):
                if data[i] not in (10, 13):
                    data[i] = 32
    return data.decode('utf-8', errors='replace')


def isolate_overloads(source, ms, target):
    """Rename every other occurrence of the FUT's name (overloads and call sites) so that
    ab.target_method_source, which takes the first name match followed by '{', finds the target."""
    data = source.encode('utf-8', errors='replace')
    keep = target['node'].child_by_field_name('name')
    root = PARSER.parse(data).root_node
    spans = [(n.start_byte, n.end_byte) for n in walk(root)
             if n.type == 'identifier' and n.text.decode() == target['name']
             and (n.start_byte, n.end_byte) != (keep.start_byte, keep.end_byte)]
    out = bytearray(data)
    for s, e in sorted(spans, reverse=True):
        out[s:e] = (target['name'] + '__other').encode()
    return out.decode('utf-8', errors='replace')


# ------------------------------------------------------------------ pool

def analyze_bug(project, bug):
    bid = bug['bug.id']
    rec = {'project': project, 'bug_id': int(bid), 'case_id': f'{project}-{bid}',
           'revision_fixed': bug['revision.id.fixed'], 'report': bug.get('report.url')}
    patch_file = PROJECTS / project / 'patches' / f'{bid}.src.patch'
    touched = parse_patch(patch_file.read_text(errors='replace'))
    rec['patched_files'] = sorted(touched)
    trig = PROJECTS / project / 'trigger_tests' / bid
    rec['trigger_tests'] = re.findall(r'^--- (\S+)', trig.read_text(errors='replace'), re.M) if trig.exists() else []
    if len(touched) != 1:
        return {**rec, 'eligible': False, 'reason': 'E1_multiple_files'}
    path, lines = next(iter(touched.items()))
    if not path.endswith('.java'):
        return {**rec, 'eligible': False, 'reason': 'E1_non_java'}
    source = fixed_source(project, bug, path)
    if source is None:
        return {**rec, 'eligible': False, 'reason': 'source_unavailable'}
    ms = methods(source)
    enclosing = {id(m): m for m in (innermost(ms, ln) for ln in lines) if m}
    if any(innermost(ms, ln) is None for ln in lines):
        return {**rec, 'eligible': False, 'reason': 'E1_change_outside_method'}
    if len(enclosing) != 1:
        return {**rec, 'eligible': False, 'reason': 'E1_multiple_methods'}
    m = next(iter(enclosing.values()))
    rec.update({'file': path, 'fut_name': m['name'], 'fut_kind': m['kind'], 'fut_classes': m['classes'],
                'fut_lines': [m['start'], m['end']], 'patched_lines': lines,
                'fut_loc': m['end'] - m['start'] + 1})
    if m['anonymous'] or not m['classes']:
        return {**rec, 'eligible': False, 'reason': 'E2_anonymous_or_local'}
    if not m['has_body'] or 'abstract' in m['modifiers']:
        return {**rec, 'eligible': False, 'reason': 'E2_no_body'}
    if 'private' in m['modifiers']:
        return {**rec, 'eligible': False, 'reason': 'E2_private'}
    if m['body_start'] and any(ln < m['body_start'] for ln in lines):
        return {**rec, 'eligible': False, 'reason': 'E3_signature_changed'}
    sig = signature_of(m, source)
    rec['fut_signature'] = sig
    rec['parameter_count'] = len(ab.signature_parameter_names(sig))
    analysis_source = blank_comments(isolate_overloads(source, ms, m))
    body = ab.target_method_source(analysis_source, sig)
    bounds = ab.target_method_line_bounds(analysis_source, sig)
    if not body or not bounds or abs(bounds[0] - m['start']) > 3:
        return {**rec, 'eligible': False, 'reason': 'analyzer_could_not_locate_fut'}
    bva = ab.classify_boundary_strength('', analysis_source, sig, ab.ast_features(''))
    items = ab.control_flow_obligation_items(body, sig)
    cfa = Counter(i['construct'] for i in items
                  if i['construct'] in CFA_CONSTRUCTS and not i.get('excluded_from_main_control_flow'))
    rec.update({
        'bva_applicable_items': len(bva['boundary_applicable_items']),
        'bva_categories': sorted({i['category'] for i in bva['boundary_applicable_items']}),
        'cfa_constructs': dict(cfa),
        'A1_bva': len(bva['boundary_applicable_items']) >= 1,
        'A2_cfa': sum(cfa.values()) >= 1,
        'source_sha256': hashlib.sha256(source.encode()).hexdigest(),
    })
    if not (rec['A1_bva'] or rec['A2_cfa']):
        return {**rec, 'eligible': False, 'reason': 'not_applicable'}
    return {**rec, 'eligible': True, 'reason': None}


def build_pool(projects):
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    for project in projects:
        for bug in read_bugs(project):
            try:
                rows.append(analyze_bug(project, bug))
            except Exception as exc:  # recorded, never silently dropped
                rows.append({'project': project, 'bug_id': int(bug['bug.id']),
                             'case_id': f"{project}-{bug['bug.id']}", 'eligible': False,
                             'reason': f'analysis_error: {type(exc).__name__}: {exc}'[:300]})
        print(project, sum(r['project'] == project for r in rows), 'bugs,',
              sum(r['project'] == project and r['eligible'] for r in rows), 'eligible', flush=True)
    with (OUT / 'candidate_pool.jsonl').open('w') as fh:
        for r in rows:
            fh.write(json.dumps(r, sort_keys=True) + '\n')
    summary = {
        'total_active_bugs': len(rows),
        'eligible': sum(r['eligible'] for r in rows),
        'reasons': Counter(r['reason'] or 'eligible' for r in rows).most_common(),
        'eligible_by_project': Counter(r['project'] for r in rows if r['eligible']).most_common(),
        'eligible_A1_only': sum(r['eligible'] and r['A1_bva'] and not r['A2_cfa'] for r in rows),
        'eligible_A2_only': sum(r['eligible'] and r['A2_cfa'] and not r['A1_bva'] for r in rows),
        'eligible_both': sum(r['eligible'] and r['A1_bva'] and r['A2_cfa'] for r in rows),
    }
    (OUT / 'candidate_pool_summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--projects', nargs='*', default=sorted(REPO_NAMES))
    args = ap.parse_args()
    build_pool(args.projects)


if __name__ == '__main__':
    main()
