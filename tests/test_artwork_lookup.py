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


# -- v2.3.2: an artist with one obscure Fanart.tv image, found on a live library ---------
# "Under The Influence Of Giants": MusicBrainz listed "Home Town Hero" (alias of that name,
# score 100) above the entry actually called that (score 86); the alias won and its Fanart.tv
# record is empty. The real entry's only Fanart.tv image is an album cover, which was ignored.
# A Wikimedia text search then offered a scanned book (a PDF), and a pasted images.fanart.tv
# URL was refused with 403.

def test_an_entry_named_the_artist_beats_one_that_only_lists_it_as_an_alias():
    pick = artwork_sync.pick_musicbrainz_artist
    alias_only = _cand('Home Town Hero', score=100, aliases=['Under the Influence of Giants'], mbid='alias')
    exact = _cand('Under the Influence of Giants', score=86, mbid='exact')
    assert pick([alias_only, exact], 'Under The Influence Of Giants')['id'] == 'exact'
    # With no exact entry the alias still counts, as before.
    assert pick([alias_only], 'Under The Influence Of Giants')['id'] == 'alias'


def test_an_album_cover_is_the_last_resort_for_an_artist_with_nothing_else():
    cover = 'https://assets.fanart.tv/fanart/x-63fa31ca9c462.jpg'

    def fake(url, **kw):
        if 'musicbrainz' in url:
            return _Resp(200, {'artists': [_cand('Under the Influence of Giants', mbid='exact')]})
        return _Resp(200, {'name': 'x', 'albums': {'a1': {'albumcover': [{'url': cover}], 'albumcover_count': 1}}})

    got = _with_get(fake, lambda: artwork_sync.search_fanarttv('Under The Influence Of Giants', 'k' * 32))
    assert got and got['folder'] == cover and got['poster'] == cover
    assert cover in _with_get(fake, lambda: artwork_sync._fanarttv_images('Under The Influence Of Giants', 'k' * 32))


def test_a_real_artist_image_still_beats_an_album_cover():
    def fake(url, **kw):
        if 'musicbrainz' in url:
            return _Resp(200, {'artists': [_cand('Weezer', mbid='m')]})
        return _Resp(200, {'artistthumb': [{'url': 'http://t/thumb.jpg'}],
                           'albums': {'a': {'albumcover': [{'url': 'http://t/cover.jpg'}]}}})

    assert _with_get(fake, lambda: artwork_sync.search_fanarttv('Weezer', 'k' * 32))['folder'] == 'http://t/thumb.jpg'


def test_a_fanart_website_image_url_is_rewritten_to_the_host_a_server_can_fetch():
    n = artwork_sync.normalize_image_url
    assert n('https://images.fanart.tv/fanart/a-1.jpg') == 'https://assets.fanart.tv/fanart/a-1.jpg'
    assert n('https://IMAGES.fanart.tv/x.jpg?v=2') == 'https://assets.fanart.tv/x.jpg?v=2'
    assert n('https://assets.fanart.tv/fanart/a-1.jpg') == 'https://assets.fanart.tv/fanart/a-1.jpg'
    assert n('https://example.com/images.fanart.tv/x.jpg') == 'https://example.com/images.fanart.tv/x.jpg'
    assert n('') == '' and n(None) is None


class _Stream:
    def __init__(self, body, status=200):
        self.status_code, self._body, self.headers = status, body, {}

    def iter_content(self, chunk_size=8192):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i:i + chunk_size]


def _download(body, status=200):
    import shutil
    import tempfile
    d = tempfile.mkdtemp(prefix='vidshelf-dl-')
    dest = os.path.join(d, 'folder.jpg')
    seen = []
    original_get, original_safe = artwork_sync.requests.get, artwork_sync._is_safe_download_url
    artwork_sync.requests.get = lambda url, **kw: seen.append(url) or _Stream(body, status)
    artwork_sync._is_safe_download_url = lambda url: True
    try:
        ok = artwork_sync.download_image('https://images.fanart.tv/fanart/a-1.jpg', dest)
        return ok, os.path.exists(dest), seen
    finally:
        artwork_sync.requests.get, artwork_sync._is_safe_download_url = original_get, original_safe
        shutil.rmtree(d, ignore_errors=True)


def test_download_image_saves_real_images_and_fetches_the_usable_host():
    ok, saved, seen = _download(b'\xff\xd8\xff\xe0' + b'0' * 5000)
    assert ok and saved and seen == ['https://assets.fanart.tv/fanart/a-1.jpg']
    assert _download(b'\x89PNG\r\n\x1a\n' + b'0' * 50)[0]
    assert _download(b'RIFF\x00\x00\x00\x00WEBP' + b'0' * 50)[0]


def test_download_image_refuses_to_save_something_that_is_not_an_image():
    for body in (b'%PDF-1.4 a scanned book', b'<!DOCTYPE html><html>Just a moment...</html>', b'', b'plain text'):
        ok, saved, _ = _download(body)
        assert not ok and not saved, body[:12]


def test_a_commons_hit_must_be_an_image_named_for_the_artist():
    pick = artwork_sync.pick_commons_image
    book = {'title': 'File:The Drama; its history, literature and influence on civilization (IA dramaitshistoryl17lond).pdf'}
    other = {'title': 'File:Some Random Landscape.jpg'}
    right = {'title': 'File:Under the Influence of Giants live 2007.jpg'}
    assert pick([book, other], 'Under The Influence Of Giants') is None
    assert pick([book, other, right], 'Under The Influence Of Giants') == right['title']
    assert pick([{'title': 'File:Weezer.pdf'}], 'Weezer') is None             # right name, not an image
    assert pick([{'title': 'File:A.jpg'}], 'Yes') is None and pick([], 'Weezer') is None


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
