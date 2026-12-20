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

    def raise_for_status(self):
        if self.status_code >= 400:
            raise OSError(f'HTTP {self.status_code}')


def _with_get(fake, fn):
    original = artwork_sync.requests.get
    artwork_sync.requests.get = fake
    try:
        return fn()
    finally:
        artwork_sync.requests.get = original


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
