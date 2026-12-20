"""Tests for the MusicBrainz / Fanart.tv artist lookup (v2.3.0).

    python tests/test_artwork_lookup.py

The lookup used to take MusicBrainz's first search hit without checking it was the
artist asked for, so an obscure or misspelled name could be filed under another artist's
pictures. These pin that a candidate counts only if its name or an alias really matches,
and that the Fanart.tv key is only ever sent as a request parameter, never stored.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import artwork_sync  # noqa: E402


def _cand(name, score=100, aliases=(), mbid=None):
    return {'id': mbid or name.lower().replace(' ', '-'), 'name': name, 'score': score,
            'aliases': [{'name': a} for a in aliases]}


def test_a_candidate_must_actually_be_the_artist():
    pick = artwork_sync.pick_musicbrainz_artist
    assert pick([_cand('Nirvana')], 'Nirvana')['name'] == 'Nirvana'
    # MusicBrainz's fuzzy first hit for an obscure name is a different artist: no match.
    assert pick([_cand('Under the Influence'), _cand('Giants')], 'Under The Influence Of Giants') is None
    assert pick([_cand('Muse Quarter')], 'Muse') is None
    assert pick([], 'Anyone') is None and pick(None, 'Anyone') is None and pick([_cand('X')], '') is None


def test_case_accents_punctuation_and_a_leading_the_do_not_matter():
    pick = artwork_sync.pick_musicbrainz_artist
    assert pick([_cand('The Raconteurs')], 'Raconteurs')
    assert pick([_cand('Killers')], 'The Killers')
    assert pick([_cand('Björk')], 'Bjork')
    assert pick([_cand("Guns N' Roses")], 'Guns N Roses')
    assert pick([_cand('MGMT')], 'mgmt')


def test_an_alias_counts_so_a_stage_name_or_spelling_variant_still_matches():
    pick = artwork_sync.pick_musicbrainz_artist
    got = pick([_cand('Beyoncé Giselle Knowles-Carter', aliases=['Beyonce', 'Queen B'])], 'Beyonce')
    assert got and got['name'].startswith('Beyonc')


def test_the_best_scored_match_wins_among_several():
    pick = artwork_sync.pick_musicbrainz_artist
    got = pick([_cand('Weezer', score=70, mbid='low'), _cand('Weezer', score=100, mbid='high')], 'Weezer')
    assert got['id'] == 'high'


class _Resp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body or {}

    def json(self):
        return self._body

    headers = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise OSError(f'HTTP {self.status_code}')


SLEEPS = []


def _with_get(fake, fn):
    """Run fn with requests.get replaced, no real sleeping, and an empty MusicBrainz cache."""
    original_get, original_sleep = artwork_sync.requests.get, artwork_sync.time.sleep
    artwork_sync.requests.get = fake
    artwork_sync.time.sleep = SLEEPS.append
    artwork_sync._MB_CACHE.clear()
    del SLEEPS[:]
    try:
        return fn()
    finally:
        artwork_sync.requests.get, artwork_sync.time.sleep = original_get, original_sleep
        artwork_sync._MB_CACHE.clear()


def test_the_key_test_reports_what_fanart_tv_said():
    t = artwork_sync.test_fanarttv_key
    assert t('') == (False, 'No key to test')
    assert _with_get(lambda *a, **k: _Resp(200), lambda: t('k' * 32))[0] is True
    bad = _with_get(lambda *a, **k: _Resp(401), lambda: t('k' * 32))
    assert bad[0] is False and 'invalid' in bad[1]
    odd = _with_get(lambda *a, **k: _Resp(503), lambda: t('k' * 32))
    assert odd[0] is False and '503' in odd[1]

    def boom(*a, **k):
        raise OSError('no route')
    down = _with_get(boom, lambda: t('k' * 32))
    assert down[0] is False and 'reach' in down[1]


def test_the_key_is_sent_as_a_parameter_and_never_stored_in_the_result():
    key = 'secretkey' + '1' * 20
    seen = []

    def fake(url, **kw):
        seen.append((url, kw))
        if 'musicbrainz' in url:
            return _Resp(200, {'artists': [_cand('Weezer', mbid='mbid-weezer')]})
        return _Resp(200, {'artistthumb': [{'url': 'http://img/t.jpg'}], 'artistbackground': [{'url': 'http://img/b.jpg'}]})

    result = _with_get(fake, lambda: artwork_sync.search_fanarttv('Weezer', key))
    assert result and result['folder'] == 'http://img/t.jpg' and result['fanart'] == 'http://img/b.jpg'
    fanart_calls = [(u, kw) for u, kw in seen if 'fanart.tv' in u]
    assert fanart_calls and fanart_calls[0][1]['params'] == {'api_key': key}
    assert key not in fanart_calls[0][0], 'the key ended up in the URL'
    assert key not in str(result), 'the key ended up in the stored result'


def test_no_matching_musicbrainz_artist_means_fanart_tv_is_not_even_asked():
    seen = []

    def fake(url, **kw):
        seen.append(url)
        return _Resp(200, {'artists': [_cand('Some Other Band')]})

    assert _with_get(fake, lambda: artwork_sync.search_fanarttv('Under The Influence Of Giants', 'k' * 32)) is None
    assert not any('fanart.tv' in u for u in seen)
    assert _with_get(fake, lambda: artwork_sync.search_musicbrainz('Under The Influence Of Giants')) is None


# -- MusicBrainz rate limiting (v2.3.1) ----------------------------------------
# MusicBrainz allows ~1 request/second and answers faster callers with 503 "busy". The
# lookup used to treat that 503 as "no such artist", so a real artist could silently get
# no artwork. Found on a live instance: the first request returned 200 and the next two,
# a second apart, returned 503.

def _mb_ok(name='Weezer'):
    return _Resp(200, {'artists': [_cand(name, mbid='mbid-' + name)]})


def test_a_busy_musicbrainz_is_retried_and_then_succeeds():
    calls = []

    def fake(url, **kw):
        calls.append(url)
        if len(calls) < 3:
            busy = _Resp(503)
            busy.headers = {'Retry-After': '2'}
            return busy
        return _mb_ok()

    got = _with_get(fake, lambda: artwork_sync._musicbrainz_match('Weezer'))
    assert got and got['id'] == 'mbid-Weezer' and len(calls) == 3
    assert any(s >= 2 for s in SLEEPS), f'Retry-After was not honoured: {SLEEPS}'


def test_a_musicbrainz_that_stays_busy_is_not_taken_as_no_such_artist():
    calls = []

    def fake(url, **kw):
        calls.append(url)
        return _Resp(503)

    def run():
        first = artwork_sync._musicbrainz_match('Weezer')
        n = len(calls)
        artwork_sync._musicbrainz_match('Weezer')
        return first, n, len(calls)

    first, after_first, after_second = _with_get(fake, run)
    assert first is None and after_first == artwork_sync._MB_TRIES
    assert after_second > after_first, 'a failed lookup was cached, so it was never retried'


def test_one_artist_is_looked_up_once_however_many_sources_ask():
    calls = []

    def fake(url, **kw):
        calls.append(url)
        return _mb_ok()

    def run():
        for _ in range(3):
            artwork_sync._musicbrainz_match('Weezer')
        return len(calls)

    assert _with_get(fake, run) == 1


def test_a_genuine_no_match_is_cached_but_only_when_musicbrainz_really_answered():
    calls = []

    def fake(url, **kw):
        calls.append(url)
        return _Resp(200, {'artists': [_cand('Somebody Else')]})

    def run():
        artwork_sync._musicbrainz_match('Nobody Known')
        artwork_sync._musicbrainz_match('Nobody Known')
        return len(calls)

    assert _with_get(fake, run) == 1


def test_requests_are_spaced_and_identify_the_app_with_a_contact_url():
    seen = []

    def fake(url, **kw):
        seen.append(kw.get('headers', {}).get('User-Agent', ''))
        return _mb_ok()

    def run():
        artwork_sync._MB_LAST[0] = artwork_sync.time.monotonic()      # a request just happened
        artwork_sync._musicbrainz_get('https://musicbrainz.org/ws/2/artist/?query=x')

    _with_get(fake, run)
    assert SLEEPS and 0 < SLEEPS[0] <= artwork_sync._MB_MIN_INTERVAL, SLEEPS
    assert 'github.com/andysom25/Vidshelf' in seen[0]


# -- retrying artists that still have no artwork (v2.3.1) ---------------------------

def test_an_artist_with_no_artwork_is_retried_hourly_and_one_with_artwork_never():
    import shutil
    import tempfile
    root = tempfile.mkdtemp(prefix='vidshelf-retry-')
    calls = []
    original = artwork_sync.sync_artist_artwork
    try:
        for name, art in (('Has_Art', True), ('Bare_One', False), ('Bare_Two', False), ('Bare_Three', False)):
            os.makedirs(os.path.join(root, name))
            if art:
                open(os.path.join(root, name, 'folder.jpg'), 'wb').write(b'x')
        artwork_sync.sync_artist_artwork = lambda path, cfg, force=False: calls.append(os.path.basename(path)) or {'success': False}
        watcher = artwork_sync.ArtworkWatcher(root, lambda: {})
        watcher._retry_missing_artwork({})
        assert calls == ['Bare_One', 'Bare_Three'] or len(calls) == artwork_sync.ArtworkWatcher.RETRY_PER_POLL, calls
        assert 'Has_Art' not in calls, 'a folder that already has artwork was looked up again'
        first = list(calls)

        watcher._retry_missing_artwork({})                       # next poll: the others are due, these are not
        assert not set(first) & set(calls[len(first):]), 'retried inside the hour'
        assert len(set(calls)) == 3

        watcher._retry_missing_artwork({})                       # all three tried within the hour
        assert len(calls) == 3
        for folder in list(watcher._retry_after):                # an hour later
            watcher._retry_after[folder] = 0
        watcher._retry_missing_artwork({})
        assert len(calls) == 3 + artwork_sync.ArtworkWatcher.RETRY_PER_POLL
    finally:
        artwork_sync.sync_artist_artwork = original
        shutil.rmtree(root, ignore_errors=True)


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
