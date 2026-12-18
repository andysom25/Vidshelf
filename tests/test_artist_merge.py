"""Tests for artist_merge.py -- merging artist folders that are really one artist.

    python tests/test_artist_merge.py

This moves media, so the tests are mostly about what it must refuse to do: group two
different artists, overwrite or delete a video, merge something other than what was
previewed, or leave the tracker pointing at the folder it just removed.
"""

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import artist_merge  # noqa: E402

A, B, C, D = 'aaaaaaaaaaa', 'bbbbbbbbbbb', 'ccccccccccc', 'ddddddddddd'


def _tmp():
    return tempfile.mkdtemp(prefix='vidshelf-merge-')


def _write(root, folder, name, size=10):
    os.makedirs(os.path.join(root, folder), exist_ok=True)
    path = os.path.join(root, folder, name)
    with open(path, 'wb') as fh:
        fh.write(b'x' * size)
    return path


def _group(plan, folder):
    return next(g for g in plan['groups'] if folder in [f['folder'] for f in g['folders']])


# -- what counts as "the same artist" --------------------------------------

def test_spelling_case_underscores_and_a_leading_the_are_the_same_artist():
    for a, b in (('Foo Fighters', 'Foo_Fighters'), ('Queens of the stone age', 'Queens Of The Stone Age'),
                 ('The Killers', 'Killers'), ('Beyoncé', 'Beyonce'), ('Simon & Garfunkel', 'Simon and Garfunkel'),
                 ('sneaker pimps', 'Sneaker Pimps')):
        assert artist_merge.relation(a, b) == 'same', (a, b)


def test_a_close_misspelling_is_suggested_but_not_called_the_same():
    assert artist_merge.relation('The Raconteurs', 'The Racontuers') == 'similar'
    assert artist_merge.relation('Red Hot Chili Peppers', 'Red Hot Chilli Peppers') == 'similar'


def test_different_artists_are_never_grouped():
    for a, b in (('Muse', 'Mouse'), ('Blink 182', 'Blink 183'), ('Sum 41', 'Sum 42'),
                 ('Weezer', 'Weird Al Yankovic'), ('Nirvana', 'Nirvana Tribute Band'),
                 ('The Strokes', 'The Stokes'),   # short enough that one letter is a different band
                 ('Cake', 'Cage'), ('Yes', 'Yo')):
        assert artist_merge.relation(a, b) is None, (a, b)


# -- planning ----------------------------------------------------------------

def test_plan_suggests_groups_and_moves_nothing():
    tmp = _tmp()
    try:
        _write(tmp, 'The_Raconteurs', f'The Raconteurs - Steady-{A}.mp4')
        _write(tmp, 'The_Raconteurs', f'The Raconteurs - Level-{B}.mp4')
        stray = _write(tmp, 'The_Racontuers', f'The Racontuers - Broken Boy-{C}.mp4')
        _write(tmp, 'Weezer', f'Weezer - Buddy Holly-{D}.mp4')
        plan = artist_merge.plan(tmp)
        assert plan['error'] is None and len(plan['groups']) == 1
        g = plan['groups'][0]
        assert g['keep'] == 'The_Raconteurs', 'the folder with more videos survives by default'
        assert g['kind'] == 'similar'
        assert [m['to_name'] for m in g['moves']] == [f'The Raconteurs - Broken Boy-{C}.mp4']
        assert g['rename_count'] == 1
        assert os.path.exists(stray), 'planning moved something'
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_person_can_choose_which_folder_survives():
    tmp = _tmp()
    try:
        # Distinct names rather than a case-only pair: those cannot coexist on a
        # case-insensitive filesystem (Windows, most NAS shares).
        _write(tmp, 'sneaker_pimps', f'sneaker pimps - Spin Spin Sugar-{A}.mp4')
        _write(tmp, 'Sneaker Pimps', f'Sneaker Pimps - 6 Underground-{B}.mp4')
        gid = artist_merge.plan(tmp)['groups'][0]['id']
        chosen = artist_merge.plan(tmp, choices={gid: 'Sneaker Pimps'})['groups'][0]
        assert chosen['keep'] == 'Sneaker Pimps'
        assert chosen['moves'][0]['to_name'] == f'Sneaker Pimps - Spin Spin Sugar-{A}.mp4'
        # A choice that is not one of the group's folders is ignored, not trusted.
        bogus = artist_merge.plan(tmp, choices={gid: '../../etc'})['groups'][0]
        assert bogus['keep'] in ('sneaker_pimps', 'Sneaker Pimps')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_root_that_looks_unmounted_is_refused():
    tmp = _tmp()
    try:
        assert artist_merge.plan(tmp)['error']
        assert artist_merge.plan(os.path.join(tmp, 'missing'))['error']
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# -- applying ------------------------------------------------------------------

def test_merge_moves_renames_and_removes_the_emptied_folder():
    tmp = _tmp()
    try:
        _write(tmp, 'The_Raconteurs', f'The Raconteurs - Steady-{A}.mp4')
        _write(tmp, 'The_Raconteurs', f'The Raconteurs - Level-{B}.mp4')
        _write(tmp, 'The_Raconteurs', 'folder.jpg', 5)
        _write(tmp, 'The_Racontuers', f'The Racontuers - Broken Boy-{C}.mp4')
        _write(tmp, 'The_Racontuers', f'Some Unrelated Upload Title-{D}.mp4')
        _write(tmp, 'The_Racontuers', 'folder.jpg', 7)
        group = artist_merge.plan(tmp)['groups'][0]
        out = artist_merge.apply_group(tmp, group)
        assert len(out['moved']) == 2 and not out['failed']
        names = sorted(os.listdir(os.path.join(tmp, 'The_Raconteurs')))
        assert f'The Raconteurs - Broken Boy-{C}.mp4' in names
        assert f'Some Unrelated Upload Title-{D}.mp4' in names, 'a name with no artist prefix is moved untouched'
        assert not os.path.exists(os.path.join(tmp, 'The_Racontuers')), 'emptied folder should be removed'
        assert out['removed_folders'] == ['The_Racontuers']
        # The survivor keeps its own artwork; the stray copy was only in the way.
        assert os.path.getsize(os.path.join(tmp, 'The_Raconteurs', 'folder.jpg')) == 5
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_artwork_is_adopted_when_the_survivor_has_none():
    tmp = _tmp()
    try:
        _write(tmp, 'Foo_Fighters', f'Foo Fighters - Everlong-{A}.mp4')
        _write(tmp, 'Foo_Fighters', f'Foo Fighters - Monkey Wrench-{B}.mp4')
        _write(tmp, 'FooFighters', 'folder.jpg', 9)
        artist_merge.apply_group(tmp, artist_merge.plan(tmp)['groups'][0])
        assert os.path.getsize(os.path.join(tmp, 'Foo_Fighters', 'folder.jpg')) == 9
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_misspelled_folder_is_fully_removed_when_both_have_app_bookkeeping_files():
    # The real case: the correctly spelled folder was empty except for title-cards.json,
    # the misspelled one held the videos, and its own title-cards.json used to keep the
    # folder alive after the merge.
    tmp = _tmp()
    try:
        _write(tmp, 'The_Raconteurs', 'title-cards.json', 2)
        _write(tmp, 'The_Racontuers', 'title-cards.json', 9)
        _write(tmp, 'The_Racontuers', f'The Racontuers - Broken Boy-{A}.mp4')
        _write(tmp, 'The_Racontuers', 'folder.jpg', 4)
        gid = artist_merge.plan(tmp)['groups'][0]['id']
        group = artist_merge.plan(tmp, choices={gid: 'The_Raconteurs'})['groups'][0]
        assert group['keep'] == 'The_Raconteurs' and not group['conflicts']
        out = artist_merge.apply_group(tmp, group)
        assert out['removed_folders'] == ['The_Racontuers'] and not out['remaining_folders']
        assert not os.path.exists(os.path.join(tmp, 'The_Racontuers'))
        kept = os.path.join(tmp, 'The_Raconteurs')
        assert os.path.getsize(os.path.join(kept, 'title-cards.json')) == 2, 'survivor bookkeeping replaced'
        assert os.path.exists(os.path.join(kept, f'The Raconteurs - Broken Boy-{A}.mp4'))
        assert os.path.exists(os.path.join(kept, 'folder.jpg')), 'artwork should be adopted'
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_video_the_survivor_already_has_is_never_overwritten_or_deleted():
    tmp = _tmp()
    try:
        keep_copy = _write(tmp, 'Foo_Fighters', f'Foo Fighters - Everlong-{A}.mp4', size=100)
        _write(tmp, 'Foo_Fighters', f'Foo Fighters - Best of You-{B}.mp4', size=100)
        same_name = _write(tmp, 'Foo Fighters', f'Foo Fighters - Everlong-{A}.mp4', size=7)
        same_id = _write(tmp, 'Foo Fighters', f'Everlong (HD)-{A}.mp4', size=8)
        group = artist_merge.plan(tmp)['groups'][0]
        assert group['keep'] == 'Foo_Fighters'
        assert len(group['conflicts']) == 2 and not group['moves']
        out = artist_merge.apply_group(tmp, group)
        assert not out['moved']
        assert os.path.getsize(keep_copy) == 100, 'the surviving file was overwritten'
        assert os.path.exists(same_name) and os.path.exists(same_id), 'a conflicting file was deleted'
        assert os.path.isdir(os.path.join(tmp, 'Foo Fighters')), 'a folder that still holds files was removed'
        assert out['remaining_folders'] == ['Foo Fighters']
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_destination_that_appears_after_the_preview_is_not_overwritten():
    tmp = _tmp()
    try:
        _write(tmp, 'The_Raconteurs', f'The Raconteurs - Steady-{A}.mp4')
        _write(tmp, 'The_Raconteurs', f'The Raconteurs - Level-{B}.mp4')
        _write(tmp, 'The_Racontuers', f'The Racontuers - Broken Boy-{C}.mp4', size=3)
        group = artist_merge.plan(tmp)['groups'][0]
        late = _write(tmp, 'The_Raconteurs', f'The Raconteurs - Broken Boy-{C}.mp4', size=99)
        out = artist_merge.apply_group(tmp, group)
        assert out['failed'] and not out['moved']
        assert os.path.getsize(late) == 99
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_fingerprint_changes_when_either_folder_changes():
    tmp = _tmp()
    try:
        _write(tmp, 'Foo_Fighters', f'Foo Fighters - Everlong-{A}.mp4')
        _write(tmp, 'FooFighters', f'Foo Fighters - Walk-{B}.mp4')
        before = artist_merge.plan(tmp)['groups'][0]['fingerprint']
        assert artist_merge.plan(tmp)['groups'][0]['fingerprint'] == before
        _write(tmp, 'FooFighters', f'Foo Fighters - Learn to Fly-{C}.mp4')
        assert artist_merge.plan(tmp)['groups'][0]['fingerprint'] != before
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_subfolders_are_left_in_place_and_keep_their_folder():
    tmp = _tmp()
    try:
        _write(tmp, 'Foo_Fighters', f'Foo Fighters - Everlong-{A}.mp4')
        _write(tmp, 'FooFighters', f'Foo Fighters - Walk-{B}.mp4')
        os.makedirs(os.path.join(tmp, 'FooFighters', 'extras'))
        out = artist_merge.apply_group(tmp, artist_merge.plan(tmp)['groups'][0])
        assert len(out['moved']) == 1
        assert os.path.isdir(os.path.join(tmp, 'FooFighters', 'extras'))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith('test_') and callable(fn):
            try:
                fn()
                print(f'ok   {name}')
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f'FAIL {name}: {type(exc).__name__}: {exc}')
    sys.exit(1 if failures else 0)
