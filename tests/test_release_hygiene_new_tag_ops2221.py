# SPDX-License-Identifier: AGPL-3.0-or-later
"""ops #2221: main CI must not turn red because a release is a few minutes behind its tag.

The release skill merges to main, pushes the tag, then asks before it creates the GitHub release. The push to
main has already started "PR checks", so on v2.1.27 the release-hygiene job saw the new tag with no release
and failed ("newest tag has no GitHub release") until someone re-ran it. A tag younger than 15 minutes with no
release is now waiting, not wrong. An old tag with no release, or a tag whose age is unknown, still fails.
"""
import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent

GOOD = {'draft': False, 'body': 'A fix for streams that did not restart.\n\nWeb Editor -> Versions -> Update.'}
TAGS = ['v2.1.26', 'v2.1.27']
MAIN_VERSION = 'CURRENT_VERSION = "v2.1.27"\n'
NOW = 1_797_259_200.0  # a moment after the v2.1.27 tag was created


def _rh():
    spec = importlib.util.spec_from_file_location('release_hygiene', ROOT / '.github' / 'ci' / 'release_hygiene.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_new_tag_without_release_is_not_a_problem():
    # Proof test: on the base branch run_checks had no tag_age and this returned the "has no GitHub release" problem.
    rh = _rh()
    assert rh.run_checks(MAIN_VERSION, TAGS, None, 'v2.1.26', 'main', tag_age=11) == []


def test_old_tag_without_release_is_still_a_problem():
    rh = _rh()
    problems = rh.run_checks(MAIN_VERSION, TAGS, None, 'v2.1.26', 'main', tag_age=rh.NEW_TAG_GRACE_SECONDS + 1)
    assert len(problems) == 1 and 'has no GitHub release' in problems[0]


def test_tag_of_unknown_age_without_release_is_still_a_problem():
    rh = _rh()
    problems = rh.run_checks(MAIN_VERSION, TAGS, None, 'v2.1.26', 'main', tag_age=None)
    assert len(problems) == 1 and 'has no GitHub release' in problems[0]


def test_the_grace_is_15_minutes():
    rh = _rh()
    assert rh.NEW_TAG_GRACE_SECONDS == 15 * 60
    assert rh.run_checks(MAIN_VERSION, TAGS, None, 'v2.1.26', 'main', tag_age=15 * 60 - 1) == []
    assert rh.run_checks(MAIN_VERSION, TAGS, None, 'v2.1.26', 'main', tag_age=15 * 60)


def test_a_release_that_exists_is_still_judged_in_the_grace_window():
    rh = _rh()
    empty = {'draft': False, 'body': ''}
    assert rh.run_checks(MAIN_VERSION, TAGS, empty, 'v2.1.27', 'main', tag_age=30)
    assert rh.run_checks(MAIN_VERSION, TAGS, dict(GOOD, draft=True), 'v2.1.27', 'main', tag_age=30)
    assert rh.run_checks(MAIN_VERSION, TAGS, GOOD, 'v2.1.26', 'main', tag_age=30)  # latest is the older release
    assert rh.run_checks(MAIN_VERSION, TAGS, GOOD, 'v2.1.27', 'main', tag_age=30) == []


def test_the_version_rule_is_not_relaxed_by_a_new_tag():
    rh = _rh()
    # The version file behind the new tag still fails, release or not.
    assert rh.run_checks('CURRENT_VERSION = "v2.1.26"\n', TAGS, None, 'v2.1.26', 'main', tag_age=30)


def test_tag_age_comes_from_the_annotated_tag_date(monkeypatch):
    rh = _rh()
    answers = {
        'git/ref/tags/v2.1.27': {'object': {'type': 'tag', 'sha': 'T1'}},
        'git/tags/T1': {'tagger': {'date': '2026-12-14T06:38:28-08:00'}},  # = 14:38:28 UTC = 1797259108
    }
    monkeypatch.setattr(rh, 'api_get', lambda repo, path: answers[path])
    assert rh.tag_age_seconds('o/r', (2, 1, 27), now=1797259108 + 90) == 90


def test_lightweight_tag_has_unknown_age(monkeypatch):
    # A lightweight tag only has its commit's date, which can be days old. Unknown keeps the strict rule.
    rh = _rh()
    monkeypatch.setattr(rh, 'api_get', lambda repo, path: {'object': {'type': 'commit', 'sha': 'C1'}})
    assert rh.tag_age_seconds('o/r', (2, 1, 27), now=NOW) is None


def test_api_trouble_never_makes_the_check_lenient(monkeypatch):
    rh = _rh()

    def boom(repo, path):
        raise OSError('network down')

    monkeypatch.setattr(rh, 'api_get', boom)
    assert rh.tag_age_seconds('o/r', (2, 1, 27), now=NOW) is None
    monkeypatch.setattr(rh, 'api_get', lambda repo, path: None)  # 404: no such ref
    assert rh.tag_age_seconds('o/r', (2, 1, 27), now=NOW) is None


def test_the_script_self_test_passes():
    assert _rh().self_test() == 0
