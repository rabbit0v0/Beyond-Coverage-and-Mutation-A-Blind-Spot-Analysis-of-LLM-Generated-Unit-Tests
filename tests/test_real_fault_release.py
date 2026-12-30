"""Check the RQ5 fault lists and prompt templates against the counts reported in the study."""
import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MANIFESTS = ROOT / 'benchmarks/real-faults/manifests'
REGIONS = {'guard_condition', 'guard_body', 'catch_block', 'default_block', 'throw_path'}


def rows(name):
    return [json.loads(line) for line in (MANIFESTS / f'{name}.jsonl').read_text().splitlines()]


def test_fault_counts():
    d4j, gb = rows('defects4j'), rows('growingbugs')
    assert (len(d4j), len(gb)) == (74, 65)
    assert sum(r['used_in_study'] for r in d4j + gb) == 136
    assert len({(r['benchmark'], r['case_id']) for r in d4j + gb}) == 139


def test_faults_have_a_blind_spot_region_and_no_local_path():
    for r in rows('defects4j') + rows('growingbugs'):
        assert r['blind_spot_regions'] and set(r['blind_spot_regions']) <= REGIONS
        assert not r['file'].startswith('/')


def test_feedback_prompts_differ_only_in_the_feedback():
    texts = []
    for name in ('coverage', 'pit', 'blind_spot'):
        text = (ROOT / f'prompts/real_fault_{name}_feedback.txt').read_text()
        text, n = re.subn(r'An automated .*?\n\{\w+\}\n', '', text, count=1, flags=re.S)
        assert n == 1
        texts.append(text.replace('listed obligation', 'listed item').replace('any obligation', 'any item'))
    assert texts[0] == texts[1] == texts[2]
