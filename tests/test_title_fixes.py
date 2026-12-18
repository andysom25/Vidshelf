"""Tests for the title-fix planner/applier and for title-card self-healing (v2.2.0).

    python tests/test_title_fixes.py

No Plex and no network: the Plex calls are replaced, because what is being pinned is
the decisions -- which videos are proposed, that a correct title is never touched, that
only what was previewed is written, and that a card recorded as done but gone from Plex
is redrawn while one that is still there is not.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import artwork_sync  # noqa: E402

FOLDERS = ['Nirvana', 'Guns_N_Roses', 'Metallica', 'The_Raconteurs']


def _item(key, title, path, locked=False):
    return {'ratingKey': key, 'title': title, 'Media': [{'Part': [{'file': path}]}],
            'Field': [{'name': 'title', 'locked': True}] if locked else []}


def test_only_titles_that_miss_their_artist_are_proposed():
    items = [
        _item('1', 'Nirvana in Bloom PbgKEjNBHqM', 'Y:\\MusicVideos\\Nirvana\\Nirvana - In Bloom (Official Music Video)-PbgKEjNBHqM.mp4'),
        _item('2', 'Nirvana - Lithium', '/data/Nirvana/Nirvana - Lithium-pkcJEvMcnEg.mp4'),       # already right
        _item('3', 'Metallica： Sad But True', '/data/Metallica/Metallica： Sad But True (Official Music Video)-A8MO7fkZc5o.mp4'),
        _item('4', 'Some Movie', '/data/Movies/Some Movie-aaaaaaaaaaa.mp4'),                       # not an artist folder
    ]
    plan = artwork_sync.plan_title_fixes(items, FOLDERS)
    assert [(p['rating_key'], p['proposed']) for p in plan] == [
        ('3', 'Metallica - Sad But True'), ('1', 'Nirvana - In Bloom')]


def test_windows_and_posix_plex_paths_both_resolve_the_folder():
    for path in ('Y:\\MusicVideos\\Nirvana\\x-aaaaaaaaaaa.mp4', '/data/MusicVideos/nirvana/x-aaaaaaaaaaa.mp4'):
        plan = artwork_sync.plan_title_fixes([_item('1', 'junk', path)], FOLDERS)
        assert plan and plan[0]['folder'] == 'Nirvana', path


def test_a_correct_title_is_never_proposed_even_if_the_filename_would_differ():
    items = [_item('1', 'Nirvana - Lithium', '/d/Nirvana/Nirvana - Lithium (Official Music Video)-pkcJEvMcnEg.mp4')]
    assert artwork_sync.plan_title_fixes(items, FOLDERS) == []


def test_the_folder_derived_artist_spelling_is_what_is_written():
    items = [_item('1', "Guns N' Roses - Paradise City", "/d/Guns_N_Roses/Guns N' Roses - Paradise City (Official Music Video)-Rbm6GXllBiw.mp4")]
    plan = artwork_sync.plan_title_fixes(items, FOLDERS)
    assert plan[0]['proposed'] == 'Guns N Roses - Paradise City' and plan[0]['artist'] == 'Guns N Roses'


def test_locked_titles_are_reported_as_locked_and_stale_prefixes_are_fixed():
    items = [_item('1', 'The Racontuers - The Raconteurs - Hands',
                   '/d/The_Raconteurs/The Raconteurs - The Raconteurs - Hands-85rzVxd6TrI.mp4', locked=True)]
    plan = artwork_sync.plan_title_fixes(items, FOLDERS)
    assert plan[0]['locked'] and plan[0]['proposed'] == 'The Raconteurs - Hands'


def test_apply_writes_only_what_still_matches_the_preview():
    set_calls = []
    original_plan, original_set, original_find = (artwork_sync.plex_plan_title_fixes,
                                                  artwork_sync.plex_set_item_title,
                                                  artwork_sync.plex_find_library_key)
    fresh = {'error': None, 'scanned': 2, 'items': [
        {'rating_key': '1', 'current': 'a', 'proposed': 'Artist - a', 'artist': 'Artist', 'folder': 'Artist', 'how': 'rewrote prefix', 'locked': False},
        {'rating_key': '2', 'current': 'b', 'proposed': 'Artist - b', 'artist': 'Artist', 'folder': 'Artist', 'how': 'rewrote prefix', 'locked': False},
    ]}
    artwork_sync.plex_plan_title_fixes = lambda cfg, root: fresh
    artwork_sync.plex_set_item_title = lambda cfg, lib, key, title: set_calls.append((key, title)) or True
    artwork_sync.plex_find_library_key = lambda cfg: '9'
    try:
        out = artwork_sync.plex_apply_title_fixes({'plex': {'music_video_library_key': '9'}}, '/root', [
            {'rating_key': '1', 'current': 'a', 'proposed': 'Artist - a'},         # matches
            {'rating_key': '2', 'current': 'b', 'proposed': 'Artist - SOMETHING'},  # proposal differs
            {'rating_key': '3', 'current': 'c', 'proposed': 'Artist - c'},         # no longer in the plan
        ])
    finally:
        artwork_sync.plex_plan_title_fixes, artwork_sync.plex_set_item_title, artwork_sync.plex_find_library_key = (
            original_plan, original_set, original_find)
    assert set_calls == [('1', 'Artist - a')], set_calls
    assert len(out['applied']) == 1 and len(out['skipped']) == 2 and not out['failed']


# -- title-card self-healing --------------------------------------------------

class _Cards:
    """Replaces card drawing, upload and the poster check for one test."""

    def __init__(self, present):
        self.present = present            # thumb -> bool
        self.uploads = []

    def __enter__(self):
        self._saved = (artwork_sync._PIL_AVAILABLE, artwork_sync.generate_title_card,
                       artwork_sync._plex_upload_poster, artwork_sync._poster_is_present,
                       artwork_sync._save_title_card_state)
        artwork_sync._PIL_AVAILABLE = True
        artwork_sync.generate_title_card = lambda *a, **k: True
        artwork_sync._plex_upload_poster = lambda cfg, key, path: self.uploads.append(key) or True
        artwork_sync._poster_is_present = lambda cfg, thumb: self.present.get(thumb, False)
        artwork_sync._save_title_card_state = lambda path, state: None
        return self

    def __exit__(self, *exc):
        (artwork_sync._PIL_AVAILABLE, artwork_sync.generate_title_card, artwork_sync._plex_upload_poster,
         artwork_sync._poster_is_present, artwork_sync._save_title_card_state) = self._saved


def _videos(*keys):
    return [{'rating_key': k, 'title': f'Artist - Song {k}', 'thumb': f'/library/metadata/{k}/thumb/1'} for k in keys]


def _recorded(*keys):
    artwork_sync._load_title_card_state_backup = artwork_sync._load_title_card_state
    artwork_sync._load_title_card_state = lambda path: {k: {'title': 't'} for k in keys}


def _restore():
    artwork_sync._load_title_card_state = artwork_sync._load_title_card_state_backup


def test_a_recorded_card_that_plex_no_longer_has_is_redrawn_when_verifying():
    _recorded('1', '2', '3')
    try:
        with _Cards({'/library/metadata/1/thumb/1': True}) as c:        # only #1 still has its poster
            out = artwork_sync._generate_title_cards_for_videos(
                {}, 'Artist', '/x', _videos('1', '2', '3'), verify=artwork_sync._VerifyBudget(None))
        assert sorted(c.uploads) == ['2', '3'] and out['healed'] == 2 and out['generated'] == 2
    finally:
        _restore()


def test_without_verification_the_marker_is_trusted_as_before():
    _recorded('1', '2')
    try:
        with _Cards({}) as c:
            out = artwork_sync._generate_title_cards_for_videos({}, 'Artist', '/x', _videos('1', '2'))
        assert c.uploads == [] and out['generated'] == 0 and out['healed'] == 0
    finally:
        _restore()


def test_new_videos_are_still_generated_and_not_counted_as_healed():
    _recorded('1')
    try:
        with _Cards({'/library/metadata/1/thumb/1': True}) as c:
            out = artwork_sync._generate_title_cards_for_videos(
                {}, 'Artist', '/x', _videos('1', '9'), verify=artwork_sync._VerifyBudget(None))
        assert c.uploads == ['9'] and out['generated'] == 1 and out['healed'] == 0
    finally:
        _restore()


def test_the_background_check_is_a_bounded_rotating_slice():
    b = artwork_sync._VerifyBudget(2, skip=3)
    took = [b.take() for _ in range(8)]
    assert took == [False, False, False, True, True, False, False, False] and b.seen == 8
    assert all(artwork_sync._VerifyBudget(None).take() for _ in range(5))


def test_a_poster_check_failing_is_not_taken_as_a_missing_card():
    """A network error must not trigger mass redrawing."""
    original = artwork_sync.requests.get

    def boom(*a, **k):
        raise OSError('plex unreachable')

    artwork_sync.requests.get = boom
    try:
        assert artwork_sync._poster_is_present({'plex': {'server_url': 'http://x', 'token': 't'}}, '/p') is True
        assert artwork_sync._poster_is_present({'plex': {'server_url': 'http://x', 'token': 't'}}, None) is False
    finally:
        artwork_sync.requests.get = original


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
    failures = 0
    for t in tests:
        try:
            t()
        except AssertionError as exc:
            failures += 1
            print(f'FAIL  {t.__name__}: {exc}')
        else:
            print(f'ok    {t.__name__}')
    print(f'\n{len(tests) - failures}/{len(tests)} passed')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
