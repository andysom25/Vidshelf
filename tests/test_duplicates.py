"""Tests for duplicates.py -- the cleanup of videos already saved more than once.

    python tests/test_duplicates.py

This deletes media, so the tests are mostly about what it must refuse to do:
delete the last copy, delete a file "against itself", trust a similar title,
sweep a root that looks unmounted, or delete something other than what the
person previewed.
"""

import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import duplicates  # noqa: E402

A = 'aaaaaaaaaaa'
B = 'bbbbbbbbbbb'
C = 'ccccccccccc'


def _write(root, artist, title, vid, size=100, age_days=0, ext='.mp4'):
    folder = os.path.join(root, artist)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f'{title}-{vid}{ext}')
    with open(path, 'wb') as fh:
        fh.write(b'x' * size)
    when = time.time() - age_days * 86400
    os.utime(path, (when, when))
    return path


def _tmp():
    return tempfile.mkdtemp(prefix='vidshelf-dup-')


def test_same_id_in_two_artist_folders_keeps_the_oldest():
    tmp = _tmp()
    try:
        original = _write(tmp, 'Artist One', 'Song', A, age_days=30)
        copy = _write(tmp, 'Artist_One', 'Song', A, age_days=1)
        plan = duplicates.plan([tmp])
        assert plan['error'] is None
        assert [c['path'] for c in plan['candidates']] == [copy]
        assert plan['groups'][0]['keep']['path'] == original
        assert plan['candidate_count'] == 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_similar_title_or_a_file_without_an_id_is_never_a_duplicate():
    tmp = _tmp()
    try:
        _write(tmp, 'Artist', 'Song', A)
        _write(tmp, 'Artist', 'Song', B)                       # same title, different video
        folder = os.path.join(tmp, 'Artist')
        for name in ('Song (live).mp4', 'Song (live) copy.mp4', 'notes.txt'):
            with open(os.path.join(folder, name), 'wb') as fh:
                fh.write(b'x')
        plan = duplicates.plan([tmp])
        assert plan['candidate_count'] == 0, plan['candidates']
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_one_copy_always_survives_however_many_duplicates():
    tmp = _tmp()
    try:
        paths = [_write(tmp, f'Folder{i}', 'Song', A, age_days=10 - i) for i in range(5)]
        plan = duplicates.plan([tmp])
        assert plan['candidate_count'] == 4
        result = duplicates.apply(plan)
        assert len(result['deleted']) == 4
        survivors = [p for p in paths if os.path.exists(p)]
        assert survivors == [paths[0]], 'exactly the oldest should remain'
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_policies_choose_the_survivor_explicitly():
    tmp = _tmp()
    try:
        old_small = _write(tmp, 'X', 'Song', A, size=50, age_days=20)
        new_big = _write(tmp, 'Y', 'Song', A, size=500, age_days=2)
        assert duplicates.plan([tmp], 'oldest')['groups'][0]['keep']['path'] == old_small
        assert duplicates.plan([tmp], 'newest')['groups'][0]['keep']['path'] == new_big
        assert duplicates.plan([tmp], 'largest')['groups'][0]['keep']['path'] == new_big
        # An unknown policy falls back to the safe default rather than erroring.
        assert duplicates.plan([tmp], 'nonsense')['policy'] == 'oldest'
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_same_physical_file_reached_twice_is_not_a_duplicate():
    """Overlapping roots (a channel folder inside the base path) list one file twice;
    deleting 'the extra' would delete the only copy."""
    tmp = _tmp()
    try:
        _write(tmp, 'Artist', 'Song', A)
        plan = duplicates.plan([tmp, os.path.join(tmp, 'Artist') + os.sep, tmp])
        # The nested root has no sub-folders, so it is refused -- but the file must
        # still not be planned against itself via the two copies of the top root.
        assert plan['candidate_count'] == 0, plan['candidates']
        assert os.path.exists(os.path.join(tmp, 'Artist', f'Song-{A}.mp4'))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_hard_link_is_not_a_duplicate_of_itself():
    tmp = _tmp()
    try:
        original = _write(tmp, 'A1', 'Song', A)
        os.makedirs(os.path.join(tmp, 'A2'))
        link = os.path.join(tmp, 'A2', f'Song-{A}.mp4')
        try:
            os.link(original, link)
        except (OSError, NotImplementedError, AttributeError):
            return  # filesystem without hard links: nothing to test
        plan = duplicates.plan([tmp])
        assert plan['candidate_count'] == 0, 'a hard link was planned for deletion'
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_root_that_looks_unmounted_is_refused_not_swept():
    tmp = _tmp()
    empty = _tmp()
    try:
        _write(tmp, 'Artist', 'Song', A)
        _write(tmp, 'Artist2', 'Song', A, age_days=-1)
        only_empty = duplicates.plan([empty])
        assert only_empty['error'] and only_empty['candidate_count'] == 0
        assert 'refusing' in only_empty['roots'][0]['error'].lower()
        # One bad root does not stop a healthy one.
        mixed = duplicates.plan([empty, tmp])
        assert mixed['error'] is None and mixed['candidate_count'] == 1
        assert any(r['error'] for r in mixed['roots'])
        assert duplicates.plan([])['error']
        assert duplicates.plan([os.path.join(tmp, 'does-not-exist')])['error']
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(empty, ignore_errors=True)


def test_apply_refuses_when_the_copy_to_keep_has_gone():
    tmp = _tmp()
    try:
        keeper = _write(tmp, 'A1', 'Song', A, age_days=9)
        victim = _write(tmp, 'A2', 'Song', A, age_days=1)
        plan = duplicates.plan([tmp])
        os.remove(keeper)               # vanishes between preview and apply
        result = duplicates.apply(plan)
        assert result['deleted'] == []
        assert result['skipped'] and os.path.exists(victim), 'deleted the last remaining copy'
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_apply_refuses_an_errored_plan_and_a_missing_plan():
    assert duplicates.apply(None)['error']
    assert duplicates.apply({'error': 'boom', 'candidates': [{'path': 'x', 'keeper_path': 'y'}]})['deleted'] == []


def test_apply_deletes_only_the_planned_files():
    tmp = _tmp()
    try:
        keep = _write(tmp, 'A1', 'Song', A, age_days=9)
        gone = _write(tmp, 'A2', 'Song', A, age_days=1)
        other = _write(tmp, 'A1', 'Other', B)
        artwork = os.path.join(tmp, 'A1', 'folder.jpg')
        with open(artwork, 'wb') as fh:
            fh.write(b'img')
        duplicates.apply(duplicates.plan([tmp]))
        assert os.path.exists(keep) and os.path.exists(other) and os.path.exists(artwork)
        assert not os.path.exists(gone)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_one_apply_is_capped_and_reports_what_remains():
    tmp = _tmp()
    try:
        for i in range(duplicates.SAFETY_MAX_DELETIONS + 5):
            vid = f'{i:011d}'
            _write(tmp, 'A1', f'S{i}', vid, age_days=9)
            _write(tmp, 'A2', f'S{i}', vid, age_days=1)
        plan = duplicates.plan([tmp])
        assert plan['candidate_count'] == duplicates.SAFETY_MAX_DELETIONS
        assert plan['remaining'] == 5
        result = duplicates.apply(plan)
        assert len(result['deleted']) == duplicates.SAFETY_MAX_DELETIONS
        assert duplicates.plan([tmp])['candidate_count'] == 5, 'the next scan should find the rest'
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_plan_id_changes_when_the_library_changes():
    tmp = _tmp()
    try:
        _write(tmp, 'A1', 'Song', A, age_days=9)
        _write(tmp, 'A2', 'Song', A, age_days=1)
        first = duplicates.plan([tmp])['plan_id']
        assert first == duplicates.plan([tmp])['plan_id'], 'plan_id must be stable'
        _write(tmp, 'A3', 'Song', A, age_days=0)
        assert duplicates.plan([tmp])['plan_id'] != first
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_download_tracker_is_never_touched():
    """Same rule as retention: deleting a file must not make the monitor fetch it again."""
    source = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               'duplicates.py'), encoding='utf-8').read()
    assert 'tracker' not in source.split('"""', 2)[2], 'duplicates.py must not edit the tracker'


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith('test_') and callable(f)]
    failures = 0
    for name, fn in tests:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f'FAIL  {name}: {type(exc).__name__}: {exc}')
        else:
            print(f'ok    {name}')
    print(f'\n{len(tests) - failures}/{len(tests)} passed')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
