"""Route-level smoke tests: every registered route, exercised via Flask's
test client.

    python tests/test_routes.py

This is not a functional test suite — it does not assert that downloading a
video works. It asserts the things that break silently during a refactor:

- every route is still registered, and none disappeared
- no route 500s on a plain request
- every non-public route rejects an unauthenticated caller instead of
  leaking data or crashing
- the dashboard template still renders, with its static assets wired up

That last one matters because v1.2.1 moved 2,800 lines of CSS/JS out of the
template into static files. A typo in a url_for() there renders a blank page
that still returns HTTP 200, which no status-code check would catch.

These are also the prerequisite for splitting app.py into blueprints: a
50-route rewrite with nothing verifying the routes still exist is exactly how
an endpoint quietly goes missing.
"""

import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_ORIGINAL_CWD = os.getcwd()
_WORK = tempfile.mkdtemp(prefix='vidshelf-routes-test-')
os.environ['VIDSHELF_DATA_DIR'] = os.path.join(_WORK, 'data')
os.environ.setdefault('ADMIN_PASSWORD', 'routes-test-password')

import app as app_module  # noqa: E402
import state  # noqa: E402

app_module.app.config['TESTING'] = True

# Reachable without a session. Everything else must reject anonymous callers.
# favicon belongs here deliberately: it serves a static inline SVG, and
# browsers request it on the login page before any session exists.
PUBLIC_ENDPOINTS = {'login', 'logout', 'static', 'favicon', 'healthz'}


def _client(authenticated):
    client = app_module.app.test_client()
    if authenticated:
        with client.session_transaction() as sess:
            sess['username'] = 'admin'
    return client


def _routes():
    """Every GET-able rule with no URL parameters — the ones a smoke test can
    call blind. Parameterised routes are covered by the registration test."""
    for rule in app_module.app.url_map.iter_rules():
        if rule.arguments:
            continue
        if 'GET' not in rule.methods:
            continue
        yield rule


def _all_unparameterised_routes():
    """Every rule with no URL parameters, *whatever* methods it accepts.

    Deliberately separate from _routes(): that one drops anything without GET,
    which is fine for a "does it 500 on a plain visit" smoke test and wrong for
    an auth sweep. `/api/artwork/swap_noauth` is POST-only, so it was filtered
    out here — one method check above the assertion that was supposed to be
    covering it — and went unauthenticated for five releases.
    """
    for rule in app_module.app.url_map.iter_rules():
        if rule.arguments:
            continue
        yield rule


def test_routes_are_registered():
    # A bare count would be brittle; what matters is that the known areas are
    # all still present after any restructuring.
    paths = {str(r) for r in app_module.app.url_map.iter_rules()}
    expected = [
        '/', '/login', '/logout', '/dashboard',
        '/api/stats', '/api/channels', '/api/download',
        '/api/downloads/progress', '/api/downloads/clear',
        '/api/system/health', '/api/system/version',
        '/api/plex/libraries',
        # v1.5.0 — unattended monitoring, notifications, retention
        '/api/monitor/status', '/api/monitor/config', '/api/monitor/run',
        '/api/notifications/config', '/api/notifications/test',
        '/api/retention/config', '/api/retention/plan', '/api/retention/apply',
    ]
    missing = [p for p in expected if p not in paths]
    assert not missing, f'routes disappeared: {missing}'
    # 53 at the time of writing; a floor rather than an exact count, so
    # adding routes doesn't fail the suite but losing a batch does.
    assert len(paths) >= 50, f'only {len(paths)} routes registered; expected 50+'


def test_no_route_500s_when_authenticated():
    client = _client(authenticated=True)
    failures = []
    for rule in _routes():
        if rule.endpoint in ('logout', 'static'):
            continue  # logout destroys the session the rest of the loop needs
        try:
            resp = client.get(str(rule))
        except Exception as exc:  # noqa: BLE001
            failures.append(f'{rule} raised {type(exc).__name__}: {exc}')
            continue
        if resp.status_code >= 500:
            failures.append(f'{rule} -> HTTP {resp.status_code}')
    assert not failures, 'routes erroring:\n  ' + '\n  '.join(failures)


def test_protected_routes_reject_anonymous_callers():
    """Every non-public route must refuse an anonymous caller *before* it does
    anything else.

    This test had two blind spots until v1.7.0, and
    `/api/artwork/search_noauth` sat in both of them for five releases while
    serving artist artwork searches — and outbound requests to four external
    APIs — to anyone who could reach the port:

    1. **It only treated 200 as a failure.** A route that validates its
       parameters before checking the session answers a bare probe with 400, so
       it looked compliant. `?artist=Nirvana` returned 200 to an anonymous
       caller the whole time.
    2. **It only issued GET — and could not have done otherwise.** The
       `_routes()` helper it iterated drops any rule without GET in its methods,
       so `/api/artwork/swap_noauth`, being POST-only, was filtered out one line
       above the assertion meant to cover it. Adding POST to the loop below is
       not enough on its own; this now iterates
       `_all_unparameterised_routes()`. Found by registering a throwaway
       POST-only open route and watching the "fixed" sweep still pass.

    Hence the stricter rule below: anonymous requests get 302 (pages), 401/403
    (APIs) or 405 (wrong method), and *nothing else*. A 400 or a 200 both mean
    the handler ran before the auth check. Verified against the real route table
    — 57 routes already satisfied this; exactly the two above did not.
    """
    client = _client(authenticated=False)
    ALLOWED = {301, 302, 401, 403, 405}
    leaked = []
    for rule in _all_unparameterised_routes():
        if rule.endpoint in PUBLIC_ENDPOINTS:
            continue
        for method in ('GET', 'POST'):
            if method not in rule.methods:
                continue
            resp = client.open(str(rule), method=method,
                               json={} if method == 'POST' else None)
            if resp.status_code not in ALLOWED:
                leaked.append(
                    f'{method} {rule} -> HTTP {resp.status_code} without a session '
                    f'(expected one of {sorted(ALLOWED)})')
    assert not leaked, (
        'Unauthenticated access problems. A 400 is as much a failure as a 200 '
        'here: it means the handler validated input before checking the '
        'session.\n  ' + '\n  '.join(leaked))


def test_artwork_endpoints_require_a_session_under_both_names():
    """The v1.7.0 fix, pinned on the exact requests that used to succeed.

    `?artist=` is the one that actually leaked — a bare call always returned 400
    and so looked fine. The `_noauth` paths are kept as aliases so an existing
    bookmark gets a 401 instead of a 404; if they are ever dropped, this test
    should be updated deliberately rather than deleted.
    """
    anon = _client(authenticated=False)
    for path in ('/api/artwork/search?artist=Nirvana',
                 '/api/artwork/search_noauth?artist=Nirvana'):
        assert anon.get(path).status_code == 401, f'{path} served an anonymous caller'
    for path in ('/api/artwork/swap', '/api/artwork/swap_noauth'):
        resp = anon.post(path, json={'artist_name': 'Nirvana',
                                     'new_image_url': 'https://example.com/a.jpg'})
        assert resp.status_code == 401, f'{path} accepted an anonymous write'

    # Authenticated callers must still get past the auth check on both names —
    # a 401 here would mean the fix broke the dashboard.
    auth = _client(authenticated=True)
    for path in ('/api/artwork/search', '/api/artwork/search_noauth'):
        assert auth.get(path).status_code != 401, f'{path} rejects a valid session'


def test_dashboard_does_not_reference_the_noauth_aliases():
    """The dashboard is the only consumer, and it should use the canonical
    names — otherwise the aliases can never be retired."""
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           'static', 'js', 'dashboard.js'), encoding='utf-8') as fh:
        js = fh.read()
    assert '_noauth' not in js, 'dashboard.js still calls a deprecated _noauth alias'


def test_login_page_renders_anonymously():
    resp = _client(authenticated=False).get('/login')
    assert resp.status_code == 200
    assert b'password' in resp.get_data().lower()


def test_dashboard_renders_with_its_static_assets():
    """Guards the v1.2.1 CSS/JS extraction.

    A broken url_for() would still return 200 with a blank-looking page, so
    check the tags are actually emitted and the files actually resolve.
    """
    resp = _client(authenticated=True).get('/dashboard')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    assert '/static/css/dashboard.css' in html, 'stylesheet link missing'
    assert '/static/js/dashboard.js' in html, 'script tag missing'
    # The markup itself must still be there, not just the asset tags.
    for marker in ['sidebar', 'page-dashboard', 'version-current']:
        assert marker in html, f'dashboard markup missing: {marker}'
    # Nothing should have been left inlined by the extraction.
    assert '<style' not in html, 'inline <style> left in the template'


def test_artists_page_has_its_search_and_filter_controls():
    """Guards the wiring, which lives across three files.

    The controls are markup in the template, styling in dashboard.css and
    handlers in dashboard.js. A rename in one and not the others produces a
    filter bar that renders but does nothing — no error, no failing status
    code, just a dead control. The JS logic itself is covered by
    tests/test_artists_filter.js.
    """
    html = _client(authenticated=True).get('/dashboard').get_data(as_text=True)

    for element_id in ['artist-search', 'artist-filter-artwork',
                       'artist-filter-videos', 'artist-sort',
                       'artist-filter-summary', 'artist-search-clear']:
        assert f'id="{element_id}"' in html, f'missing control: {element_id}'

    # Handlers must actually be attached, not just the inputs present.
    assert 'onArtistFilterInput()' in html, 'search input has no handler'
    assert html.count('onchange="renderArtistList()"') >= 3, 'selects not all wired'
    assert 'resetArtistFilters()' in html, 'reset button not wired'

    js = _client(authenticated=True).get('/static/js/dashboard.js').get_data(as_text=True)
    for fn in ['function renderArtistList', 'function filterAndSortArtists',
               'function onArtistFilterInput', 'function resetArtistFilters',
               'function clearArtistSearch']:
        assert fn in js, f'handler referenced by the template is missing: {fn}'

    css = _client(authenticated=True).get('/static/css/dashboard.css').get_data(as_text=True)
    assert '.artist-filters' in css, 'filter bar styling missing'


def test_static_assets_are_served_and_non_empty():
    client = _client(authenticated=True)
    for path, needle in [
        ('/static/css/dashboard.css', '.sidebar'),
        ('/static/js/dashboard.js', 'function'),
    ]:
        resp = client.get(path)
        assert resp.status_code == 200, f'{path} -> HTTP {resp.status_code}'
        body = resp.get_data(as_text=True)
        assert len(body) > 1000, f'{path} is suspiciously small ({len(body)} bytes)'
        assert needle in body, f'{path} does not contain expected content ({needle!r})'


def test_v160_endpoints_are_registered_and_guarded():
    client = _client(authenticated=True)
    # Cancel/retry on an unknown id must report, not 500.
    assert client.post('/api/downloads/nope/cancel').status_code in (409, 404)
    assert client.post('/api/downloads/nope/retry').status_code == 404
    # Quality cap on an unknown channel.
    assert client.post('/api/channels/quality',
                       json={'url': 'https://nope', 'max_height': 1080}).status_code == 404
    assert client.post('/api/channels/quality',
                       json={'url': 'x', 'max_height': 'tall'}).status_code == 400


def test_v160_endpoints_reject_anonymous_callers():
    """These mutate state and one of them starts a download, so the auth check
    matters more than for a read-only route."""
    client = _client(authenticated=False)
    for path in ('/api/downloads/x/cancel', '/api/downloads/x/retry',
                 '/api/channels/quality'):
        assert client.post(path).status_code == 401, path


def test_stats_no_longer_reports_the_download_count_twice():
    """The v1.5.x bug: videos_count and downloads_count came from the identical
    expression, so two dashboard cards always showed the same number."""
    client = _client(authenticated=True)
    state.write_json(app_module.TRACKER_FILE,
                     {'https://c': ['a', 'b', 'c']}, indent=2)
    stats = client.get('/api/stats').get_json()
    assert stats['downloads_count'] == 3, stats
    # No check has run, so "new available" is unknown rather than 0 — claiming 0
    # would assert "nothing new" when the truth is "haven't looked".
    assert stats['new_available'] is None, stats


def test_downloads_page_offers_cancel_and_retry():
    client = _client(authenticated=True)
    js = client.get('/static/js/dashboard.js').get_data(as_text=True)
    for fn in ['function downloadActions', 'async function cancelDownload',
               'async function retryDownload']:
        assert fn in js, f'missing handler: {fn}'
    assert "'cancelled':" in js, 'no cancelled status badge'
    # And the channel quality selector.
    assert 'function changeChannelQuality' in js
    assert 'changeChannelQuality(' in js


def test_beta_badge_is_gone():
    """It said "beta" while shipping v1.5.1 with published images and CI."""
    html = _client(authenticated=True).get('/dashboard').get_data(as_text=True)
    assert '<span>beta</span>' not in html
    assert 'New Available' in html, 'stat card not relabelled'


def test_automation_settings_controls_are_present_and_wired():
    """The monitoring/retention panels span template, CSS and JS.

    A rename in one and not the others yields a control that renders and does
    nothing — no error, no bad status code. Covers the v1.5.1 brakes
    (listing cap, queue depth, free-space floor) and the automatic-prune opt-in.
    """
    client = _client(authenticated=True)
    html = client.get('/dashboard').get_data(as_text=True)
    for element_id in ['monitor-enabled', 'monitor-interval', 'monitor-max',
                       'monitor-listing', 'monitor-queue', 'monitor-freegb',
                       'retention-enabled', 'retention-keep', 'retention-auto',
                       'notify-enabled', 'notify-url']:
        assert f'id="{element_id}"' in html, f'missing control: {element_id}'

    js = client.get('/static/js/dashboard.js').get_data(as_text=True)
    for fn in ['function loadMonitorStatus', 'function saveMonitorConfig',
               'function runMonitorNow', 'function saveRetentionConfig',
               'function previewRetention', 'function applyRetention',
               'function saveNotifyConfig', 'function testNotify']:
        assert fn in js, f'handler referenced by the template is missing: {fn}'

    # The new knobs must actually be sent, not just rendered.
    for key in ['max_listing:', 'max_queue_depth:', 'min_free_gb:', 'auto_sweep:']:
        assert key in js, f'{key} never sent to the server'


def test_monitor_accepts_the_v151_brake_settings():
    client = _client(authenticated=True)
    resp = client.post('/api/monitor/config', json={
        'enabled': True, 'max_listing': 25,
        'max_queue_depth': 7, 'min_free_gb': 250})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    st = resp.get_json()['status']
    assert st['max_listing'] == 25
    assert st['max_queue_depth'] == 7
    assert st['min_free_gb'] == 250


def test_min_free_gb_zero_is_preserved_not_defaulted():
    """0 means "disable the check"; it must not be replaced by a default."""
    client = _client(authenticated=True)
    client.post('/api/monitor/config', json={'min_free_gb': 100})
    resp = client.post('/api/monitor/config', json={'min_free_gb': 0})
    assert resp.get_json()['status']['min_free_gb'] == 0


def test_retention_auto_sweep_is_a_separate_opt_in():
    """Enabling retention must not by itself start unattended deletion."""
    client = _client(authenticated=True)
    client.post('/api/retention/config', json={'enabled': True})
    cfg = state.read_json(app_module.CONFIG_FILE).get('retention', {})
    assert cfg.get('enabled') is True
    assert not cfg.get('auto_sweep'), 'auto_sweep turned on by enabling retention'

    client.post('/api/retention/config', json={'auto_sweep': True})
    cfg = state.read_json(app_module.CONFIG_FILE).get('retention', {})
    assert cfg.get('auto_sweep') is True


def test_retention_apply_refuses_without_explicit_confirmation():
    """The only irreversible endpoint in the app must not fire on a bare POST.

    The confirm token isn't a security control — the session already
    authenticates the admin — it's there so a stray request or a mis-wired
    button can't delete media.
    """
    client = _client(authenticated=True)
    assert client.post('/api/retention/apply', json={}).status_code == 400
    assert client.post('/api/retention/apply', json={'confirm': 'yes'}).status_code == 400
    assert client.post('/api/retention/apply', json={'confirm': 'delete'}).status_code == 400


def test_plex_token_is_not_returned_by_either_config_endpoint():
    """v1.6.1: the token was the prize for any script in the admin session."""
    client = _client(authenticated=True)
    secret = 'PLEX-TOKEN-SHOULD-NOT-LEAK'
    state.write_json(app_module.CONFIG_FILE,
                     {'plex': {'token': secret, 'server_url': 'http://plex.local:32400'},
                      '_secret_key': 'k'}, indent=4)

    for path in ('/api/config', '/api/plex/config'):
        body = client.get(path).get_data(as_text=True)
        assert secret not in body, f'{path} leaked the Plex token'
        assert 'token_set' in body, f'{path} does not report token_set'

    # Presence is still discoverable, which is all the UI needs.
    assert client.get('/api/plex/config').get_json()['token_set'] is True
    # And the non-secret fields still come through.
    assert client.get('/api/plex/config').get_json()['server_url'] == 'http://plex.local:32400'


def test_config_round_trip_does_not_disconnect_plex():
    """The GET no longer returns the token, so a client POSTing the document back
    would otherwise wipe it — silently disconnecting Plex."""
    client = _client(authenticated=True)
    state.write_json(app_module.CONFIG_FILE,
                     {'plex': {'token': 'KEEP-TOKEN', 'server_url': 'http://p:32400'},
                      '_secret_key': 'k'}, indent=4)

    # Exactly what the raw-config editor does: GET, then POST it back.
    document = client.get('/api/config').get_json()
    assert 'token' not in document['plex']
    assert client.post('/api/config', json=document).status_code == 200

    after = state.read_json(app_module.CONFIG_FILE)
    assert after['plex']['token'] == 'KEEP-TOKEN', 'round-trip wiped the Plex token'
    assert 'token_set' not in after['plex'], 'the presence marker was persisted'
    assert after['_secret_key'] == 'k'


def test_config_round_trip_from_a_disconnected_install_persists_no_marker():
    """The same round-trip with no Plex token stored.

    The first version of the merge dropped `token_set` only inside the branch
    that restored the token, so an install that had never connected Plex wrote
    `"token_set": false` into config.json and kept it forever — a computed
    presence flag masquerading as a stored setting. The connected case above
    passed throughout, which is why this needs its own test.
    """
    client = _client(authenticated=True)
    state.write_json(app_module.CONFIG_FILE,
                     {'plex': {'server_url': '', 'music_video_library_key': ''},
                      '_secret_key': 'k'}, indent=4)

    document = client.get('/api/config').get_json()
    assert document['plex']['token_set'] is False, 'GET should report absence explicitly'
    assert client.post('/api/config', json=document).status_code == 200

    after = state.read_json(app_module.CONFIG_FILE)
    assert 'token_set' not in after['plex'], \
        'the presence marker was persisted by a disconnected install'
    assert 'token' not in after['plex'], 'an empty token should not be invented'


def test_retried_music_video_lands_in_its_artist_folder():
    """v1.8.0 review finding — a gap in the v1.8.0 retry fix itself.

    The retry route falls back to the destination recorded on the entry, which
    fixed music videos going to ./downloads. But that recorded path is only the
    artist folder once a worker has *started* the job: the music route queues it
    with the music root, and download_video re-inits the entry with root/Artist
    later. A download cancelled while still queued keeps the root — so the
    original fix still mislaid that case, just less badly.

    Both shapes are pinned here because the connected one passed throughout.
    """
    root = '/app/music_videos_final'
    artist = 'Nine Inch Nails'
    expected = app_module._sanitize_folder_name(artist)

    # Cancelled while queued: only the root was ever recorded.
    got = app_module._music_retry_destination(root, artist)
    assert os.path.basename(os.path.normpath(got)) == expected, got

    # Failed mid-download: already the artist folder — must not nest a second.
    already = os.path.join(root, expected)
    assert app_module._music_retry_destination(already, artist) == already

    # A real channel download is untouched.
    assert app_module._music_retry_destination('./downloads', None) == './downloads'


def test_retry_folder_survives_the_lossy_tracker_key():
    """The property the retry fix actually depends on.

    The synthetic key is `artist.replace(' ', '_')`, so recovering the artist
    from it is *not* the identity — 'AC_DC' comes back as 'AC DC'. The retry
    path nonetheless has to land in the same folder the original download used,
    and it does, because `_sanitize_folder_name` collapses `[_\\s]+` to a single
    `_`, which cancels exactly that lossiness.

    That is load-bearing and it is a property of a *different* function. Pinned
    here so that changing `_sanitize_folder_name` to stop collapsing runs fails
    loudly, instead of silently sending retries to a new folder.

    Asserting artist round-trip identity instead would be a test that only
    passes for the examples it happens to pick — the same shape of false
    assurance as the v1.6.1 XSS guard that matched on variable names.
    """
    root = '/app/music_videos_final'
    for artist in ('Nirvana', 'Nine Inch Nails', 'AC/DC', 'AC_DC', 'A  B',
                   'X  Y_Z', '"Weird Al" Yankovic', '  Leading Space'):
        original = os.path.join(root, app_module._sanitize_folder_name(artist))
        recovered = app_module._artist_from_music_key(
            app_module._music_key_for_artist(artist))
        retried = app_module._music_retry_destination(root, recovered)
        assert os.path.normpath(retried) == os.path.normpath(original), (
            f'{artist!r}: retry would use {retried!r}, download used {original!r}')


def test_a_real_channel_url_is_not_mistaken_for_a_music_key():
    assert app_module._artist_from_music_key('https://www.youtube.com/@x') is None
    assert app_module._artist_from_music_key('') is None
    assert app_module._artist_from_music_key(None) is None
    assert app_module._music_key_for_artist('Nirvana').startswith('music_video_')


def test_stats_disk_usage_measures_the_media_library():
    """v1.8.2. It used to walk ./downloads — the *staging* directory.

    That looked plausible only because failed downloads leaked copies there: on
    the install where this was found it was reporting 2.6 GB of orphaned temp
    files, and dropped to 0.0 KB the moment those were cleaned up, while ~197
    videos sat on the NAS uncounted. Staging is the one directory whose size
    tells you nothing about your library.
    """
    work = tempfile.mkdtemp(prefix='vidshelf-libsize-')
    try:
        root = os.path.join(work, 'media', 'Nirvana')
        os.makedirs(root)
        for name, size in (('a.mp4', 5_000_000), ('b.mkv', 3_000_000),
                           ('folder.jpg', 50_000)):
            with open(os.path.join(root, name), 'wb') as fh:
                fh.write(b'\0' * size)

        state.write_json(app_module.CONFIG_FILE, {
            'artwork_sync': {'root_path': os.path.join(work, 'media')},
            'plex_base_path': os.path.join(work, 'media'),
            '_secret_key': 'k'}, indent=4)
        # Must drop the data, not just expire the timestamp: a stale entry is
        # now served while it refreshes, so zeroing 'at' alone would hand back
        # whatever a previous test left behind.
        app_module._invalidate_library_scan()

        stats = _client(authenticated=True).get('/api/stats').get_json()
        assert stats['disk_usage'] == 8_000_000, (
            f"expected the two video files (8 MB), got {stats['disk_usage']} — "
            'artwork must not be counted, and staging must not be measured')
        assert stats['library_videos'] == 2, stats['library_videos']
    finally:
        shutil.rmtree(work, ignore_errors=True)
        app_module._invalidate_library_scan()


def test_notification_config_never_echoes_the_url_back():
    """The webhook URL usually embeds a secret; the response must not carry it.

    It would otherwise land in browser history and any intermediate request log.
    """
    client = _client(authenticated=True)
    secret = 'https://discord.com/api/webhooks/123/SUPERSECRETTOKENVALUE'
    resp = client.post('/api/notifications/config',
                       json={'enabled': True, 'url': secret})
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'SUPERSECRETTOKENVALUE' not in body, 'full webhook URL echoed in the response'
    payload = resp.get_json()['notifications']
    assert payload['url_set'] is True
    assert payload['detected_kind'] == 'discord'


def test_monitor_settings_round_trip_and_floor_the_interval():
    client = _client(authenticated=True)
    resp = client.post('/api/monitor/config',
                       json={'enabled': True, 'interval_minutes': 1, 'max_per_channel': 3})
    assert resp.status_code == 200
    status = resp.get_json()['status']
    assert status['enabled'] is True
    # A too-short interval is clamped rather than accepted, so a typo can't
    # hammer YouTube every minute.
    assert status['interval_minutes'] >= 5, status['interval_minutes']
    assert status['max_per_channel'] == 3


def test_config_post_preserves_internal_keys():
    """POST /api/config replaces the whole document — it must not drop keys.

    The original code preserved a hardcoded pair (`_secret_key`, `_auth`),
    which was correct until `_plex_client_id` and `update_check_enabled`
    existed. Losing `_plex_client_id` makes every restart look like a new
    device to Plex, and nothing surfaces an error — so this is a regression
    guard for silent data loss, not for a crash.
    """
    client = _client(authenticated=True)

    seeded = {
        '_secret_key': 'KEEP-SECRET',
        '_auth': {'username': 'admin', 'password_hash': 'KEEP-HASH'},
        '_plex_client_id': 'KEEP-CLIENT-ID',
        '_future_internal_key': 'KEEP-ME-TOO',
        'update_check_enabled': False,
        'channels': [{'url': 'https://www.youtube.com/@example'}],
        'plex_base_path': './downloads',
    }
    state.write_json(app_module.CONFIG_FILE, seeded, indent=4)

    # A client that only round-trips the user-facing settings, as the Settings
    # page editor does.
    resp = client.post('/api/config', json={
        'channels': [],
        'plex_base_path': './elsewhere',
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)

    after = state.read_json(app_module.CONFIG_FILE)
    assert after['_secret_key'] == 'KEEP-SECRET', 'session secret dropped'
    assert after['_auth']['password_hash'] == 'KEEP-HASH', 'admin credentials dropped'
    assert after['_plex_client_id'] == 'KEEP-CLIENT-ID', 'Plex client ID dropped'
    # Any future underscore key must survive without editing the endpoint.
    assert after['_future_internal_key'] == 'KEEP-ME-TOO', 'unknown internal key dropped'
    assert after['update_check_enabled'] is False, 'update-check preference dropped'
    # The values the caller *did* send must still be applied.
    assert after['channels'] == []
    assert after['plex_base_path'] == './elsewhere'


def test_config_post_allows_overriding_an_internal_key():
    """Preserving omitted keys must not mean ignoring supplied ones."""
    client = _client(authenticated=True)
    state.write_json(app_module.CONFIG_FILE,
                     {'_plex_client_id': 'OLD', '_secret_key': 'S'}, indent=4)
    resp = client.post('/api/config', json={'_plex_client_id': 'NEW'})
    assert resp.status_code == 200
    after = state.read_json(app_module.CONFIG_FILE)
    assert after['_plex_client_id'] == 'NEW', 'explicit value was ignored'
    assert after['_secret_key'] == 'S', 'omitted internal key was dropped'


def test_config_post_rejects_a_non_object_body():
    client = _client(authenticated=True)
    assert client.post('/api/config', json=['not', 'an', 'object']).status_code == 400


def test_unknown_route_404s_rather_than_500s():
    resp = _client(authenticated=True).get('/api/definitely-not-a-real-route')
    assert resp.status_code == 404


# Generated from the app on the commit BEFORE the v1.11.0 blueprint split, and
# asserted unchanged after it. Moving 66 routes between files is a pure
# relocation, and the only thing that makes that claim checkable is pinning the
# whole surface rather than a sample of it.
#
# test_routes_are_registered above spot-checks ~20 known paths, which is the right
# shape for "the known areas still exist" and cannot notice a route that was
# dropped, duplicated under a second blueprint, or silently had a method removed.
#
# UPDATE THIS SET only when deliberately adding or removing a route, and say so in
# the commit. A diff here during a refactor means the refactor was not pure.
EXPECTED_ROUTES = {
    ('/', 'GET'),
    ('/api/artists', 'GET'),
    ('/api/artists/summary', 'GET'),
    ('/api/artists/videos', 'GET'),
    ('/api/artwork/current_image', 'GET'),
    ('/api/artwork/search', 'GET'),
    ('/api/artwork/search_noauth', 'GET'),
    ('/api/artwork/status', 'GET'),
    ('/api/artwork/swap', 'POST'),
    ('/api/artwork/swap_noauth', 'POST'),
    ('/api/artwork/sync', 'POST'),
    ('/api/browse-folder', 'POST'),
    ('/api/channel/videos', 'GET'),
    ('/api/channels', 'GET'),
    ('/api/channels/add', 'POST'),
    ('/api/channels/download-all', 'POST'),
    ('/api/channels/mode', 'POST'),
    ('/api/channels/quality', 'POST'),
    ('/api/channels/remove', 'POST'),
    ('/api/config', 'GET,POST'),
    ('/api/conversion/scan', 'POST'),
    ('/api/conversion/start', 'POST'),
    ('/api/conversion/status', 'GET'),
    ('/api/download', 'POST'),
    ('/api/downloads/<download_id>/cancel', 'POST'),
    ('/api/downloads/<download_id>/retry', 'POST'),
    ('/api/downloads/<download_id>/verify', 'GET'),
    ('/api/downloads/clear', 'POST'),
    ('/api/downloads/progress', 'GET'),
    ('/api/downloads/verify', 'POST'),
    ('/api/library/stats', 'GET'),
    ('/api/monitor/config', 'POST'),
    ('/api/monitor/run', 'POST'),
    ('/api/monitor/status', 'GET'),
    ('/api/music-video-path', 'GET,POST'),
    ('/api/music-videos/download', 'POST'),
    ('/api/music-videos/search', 'POST'),
    ('/api/notifications/config', 'POST'),
    ('/api/notifications/test', 'POST'),
    ('/api/password', 'POST'),
    ('/api/plex-base-path', 'GET,POST'),
    ('/api/plex/collections/create', 'POST'),
    ('/api/plex/collections/dedupe', 'POST'),
    ('/api/plex/collections/duplicates', 'GET'),
    ('/api/plex/collections/status', 'GET'),
    ('/api/plex/collections/sync', 'POST'),
    ('/api/plex/config', 'GET,POST'),
    ('/api/plex/discover-library', 'POST'),
    ('/api/plex/libraries', 'GET'),
    ('/api/plex/oauth/check', 'POST'),
    ('/api/plex/oauth/servers', 'POST'),
    ('/api/plex/oauth/start', 'POST'),
    ('/api/plex/title-cards/generate', 'POST'),
    ('/api/plex/titles/apply', 'POST'),
    ('/api/plex/titles/clean', 'POST'),
    ('/api/plex/titles/plan', 'GET'),
    ('/api/retention/apply', 'POST'),
    ('/api/retention/config', 'POST'),
    ('/api/retention/plan', 'GET'),
    ('/api/stats', 'GET'),
    ('/api/system/health', 'GET'),
    ('/api/system/info', 'GET'),
    ('/api/system/update-check', 'POST'),
    ('/api/system/version', 'GET'),
    ('/api/duplicates/apply', 'POST'),
    ('/api/overview/status', 'GET'),
    ('/api/duplicates/plan', 'GET'),
    ('/api/artists/merge/apply', 'POST'),
    ('/api/artwork/fanart', 'GET,POST'),
    ('/api/artwork/fanart/test', 'POST'),
    ('/api/artists/merge/plan', 'GET'),
    ('/dashboard', 'GET'),
    ('/favicon.ico', 'GET'),
    ('/healthz', 'GET'),
    ('/login', 'GET,POST'),
    ('/logout', 'POST'),
    ('/static/<path:filename>', 'GET'),
}


def test_the_complete_route_inventory_is_unchanged():
    actual = {
        (r.rule, ','.join(sorted(m for m in r.methods if m not in ('HEAD', 'OPTIONS'))))
        for r in app_module.app.url_map.iter_rules()
    }
    missing = EXPECTED_ROUTES - actual
    added = actual - EXPECTED_ROUTES
    assert not missing, (
        f'{len(missing)} route(s) disappeared: {sorted(missing)}. If this is a '
        'deliberate removal, update EXPECTED_ROUTES.')
    assert not added, (
        f'{len(added)} unexpected route(s): {sorted(added)}. If this is a '
        'deliberate addition, update EXPECTED_ROUTES.')


def test_no_route_is_registered_twice():
    """A blueprint registered on two prefixes, or a view registered under two
    blueprints, yields duplicate rules for one path — which url_map tolerates and
    which changes which handler answers."""
    seen = {}
    for r in app_module.app.url_map.iter_rules():
        seen.setdefault(r.rule, []).append(r.endpoint)
    dupes = {rule: eps for rule, eps in seen.items() if len(eps) > 1}
    # /api/artwork/search and /api/artwork/swap each carry a _noauth alias on the
    # SAME view function, which is one endpoint with two rules, not two endpoints.
    real = {rule: eps for rule, eps in dupes.items() if len(set(eps)) > 1}
    assert not real, f'the same path is served by more than one endpoint: {real}'


def test_html_is_not_cacheable_but_static_assets_are():
    """Regression, v1.12.1.

    Rendered HTML carried no cache headers at all, so a browser could reuse the
    previous release's markup indefinitely. After upgrading to v1.12.0 that meant
    the new JavaScript running against the old template: the sort/filter controls
    were simply absent, while the sidebar reported the new version because that
    value comes from an API call the stale script still makes. Indistinguishable
    from a broken release, and it would recur on every UI change.

    Static assets are deliberately NOT covered: Flask already serves them with
    Cache-Control: no-cache plus an ETag, so they revalidate for the price of a
    304. Forcing no-store there would re-download ~170 KB of JavaScript on every
    navigation to fix a problem it does not have.
    """
    client = _client(authenticated=True)

    for path in ('/dashboard', '/login'):
        resp = client.get(path, follow_redirects=False)
        # /login redirects when already authenticated; the header must be on
        # whatever HTML actually comes back.
        if resp.mimetype != 'text/html':
            continue
        cc = resp.headers.get('Cache-Control', '')
        assert 'no-store' in cc, (
            f'{path} returned HTML with Cache-Control={cc!r}. Without no-store a '
            'browser may serve markup from the previous release against the new '
            'JavaScript.')

    # And the static path must keep its revalidate-with-ETag behaviour.
    resp = client.get('/static/js/dashboard.js')
    assert resp.status_code == 200, resp.status_code
    assert 'no-store' not in resp.headers.get('Cache-Control', ''), (
        'static assets should revalidate via ETag, not be re-downloaded every '
        'time — no-store here costs ~170 KB per navigation')


# ---------------------------------------------------------------------------
# v1.12.2 hardening
# ---------------------------------------------------------------------------

def test_cross_origin_writes_are_refused():
    """A browser POST whose Origin (or Referer) is another site is refused, even
    with a valid session; same-origin and header-less (curl/script) writes pass."""
    client = _client(authenticated=True)
    url = '/api/retention/config'
    foreign = client.post(url, json={}, headers={'Origin': 'https://evil.example'})
    assert foreign.status_code == 403, foreign.status_code
    opaque = client.post(url, json={}, headers={'Origin': 'null'})
    assert opaque.status_code == 403
    by_referer = client.post(url, json={}, headers={'Referer': 'https://evil.example/x'})
    assert by_referer.status_code == 403
    same = client.post(url, json={}, headers={'Origin': 'http://localhost'})
    assert same.status_code != 403, 'same-origin write was refused'
    bare = client.post(url, json={})
    assert bare.status_code != 403, 'a header-less write (curl, scripts) was refused'
    # Reads are never gated, whatever the Origin.
    assert client.get('/api/stats', headers={'Origin': 'https://evil.example'}).status_code != 403


def test_allowed_origins_env_admits_a_proxy_host():
    client = _client(authenticated=True)
    os.environ['ALLOWED_ORIGINS'] = 'vidshelf.example.com, other.example'
    try:
        ok = client.post('/api/retention/config', json={},
                         headers={'Origin': 'https://vidshelf.example.com'})
        assert ok.status_code != 403
    finally:
        del os.environ['ALLOWED_ORIGINS']


def test_logout_is_post_only():
    client = _client(authenticated=True)
    assert client.get('/logout').status_code == 405
    with client.session_transaction() as sess:
        assert sess.get('username') == 'admin', 'GET /logout must not end the session'
    assert client.post('/logout').status_code == 302
    with client.session_transaction() as sess:
        assert 'username' not in sess


def test_download_endpoints_reject_malformed_video_ids():
    client = _client(authenticated=True)
    for bad in ('mp4', 'a', 'x&list=PL1234567', 'dQw4w9WgXcQ/../x', 'dQw4w9WgXcQQ', 12345678901):
        for path in ('/api/download', '/api/music-videos/download'):
            resp = client.post(path, json={'video_id': bad, 'channel_url': '', 'title': 't',
                                           'artist': 'a'})
            assert resp.status_code == 400, f'{path} accepted video_id {bad!r}'
    import downloader
    assert downloader.is_valid_video_id('dQw4w9WgXcQ')
    assert downloader.is_valid_video_id('a-b_c-d_e-f')
    for bad in ('', 'mp4', None, 5, 'dQw4w9WgXc!'):
        assert not downloader.is_valid_video_id(bad)
    try:
        downloader.download_video('mp4', '.', '.')
    except ValueError:
        pass
    else:
        raise AssertionError('download_video accepted an invalid id')


def test_config_post_cannot_replace_credentials():
    client = _client(authenticated=True)
    state.write_json(app_module.CONFIG_FILE,
                     {'_secret_key': 'real-key', '_auth': {'password_hash': 'real-hash'},
                      '_plex_client_id': 'old'}, indent=4)
    resp = client.post('/api/config', json={'_secret_key': 'attacker',
                                            '_auth': {'password_hash': 'attacker'},
                                            '_plex_client_id': 'new'})
    assert resp.status_code == 200
    after = state.read_json(app_module.CONFIG_FILE)
    assert after['_secret_key'] == 'real-key'
    assert after['_auth'] == {'password_hash': 'real-hash'}
    assert after['_plex_client_id'] == 'new', 'the legitimate round-trip key was blocked'


def test_plex_token_never_appears_in_a_request_url():
    """requests embeds the full URL in its exception text, which is then logged:
    a token in the query string ends up in `docker logs`."""
    import artwork_sync
    seen = []

    class Boom(Exception):
        pass

    def fake_get(url, **kwargs):
        seen.append((url, kwargs))
        raise Boom(url)

    original = artwork_sync.requests.get
    artwork_sync.requests.get = fake_get
    try:
        config = {'plex': {'server_url': 'http://plex:32400', 'token': 'SECRET-TOKEN',
                           'music_video_library_key': '7'}}
        artwork_sync.trigger_plex_refresh(config)
        artwork_sync.plex_find_library_key(config)
        artwork_sync.plex_list_libraries(config)
    finally:
        artwork_sync.requests.get = original
    assert seen, 'no Plex request was made'
    for url, kwargs in seen:
        assert 'SECRET-TOKEN' not in url, f'token in URL: {url}'
        assert 'X-Plex-Token=' not in url
        assert kwargs.get('headers', {}).get('X-Plex-Token') == 'SECRET-TOKEN'



# ---------------------------------------------------------------------------
# v1.13.0 duplicate downloads
# ---------------------------------------------------------------------------

def _no_real_downloads():
    """Swap the worker pool for a recorder so a test can queue without fetching."""
    submitted = []
    original = app_module._DOWNLOAD_EXECUTOR.submit
    app_module._DOWNLOAD_EXECUTOR.submit = lambda fn, *a, **k: submitted.append(fn)
    return submitted, original


def _reset_download_state():
    state.write_json(app_module.TRACKER_FILE, {}, indent=2)
    import downloader
    state.write_json(downloader.DOWNLOAD_TRACKER_FILE, {})


VID = 'dQw4w9WgXcQ'


def test_a_second_click_on_a_queued_video_is_refused_and_cannot_be_forced():
    client = _client(authenticated=True)
    _reset_download_state()
    submitted, original = _no_real_downloads()
    try:
        first = client.post('/api/download', json={'video_id': VID, 'channel_url': 'c', 'title': 't'})
        assert first.status_code == 200, first.get_data()
        second = client.post('/api/download', json={'video_id': VID, 'channel_url': 'c', 'title': 't'})
        assert second.status_code == 409
        body = second.get_json()
        assert body['duplicate'] and body['reason'] == 'in_progress' and body['can_force'] is False
        forced = client.post('/api/download', json={'video_id': VID, 'channel_url': 'c',
                                                    'title': 't', 'force': True})
        assert forced.status_code == 409, 'force must never bypass an in-progress download'
        assert len(submitted) == 1, f'{len(submitted)} downloads were queued for one video'
    finally:
        app_module._DOWNLOAD_EXECUTOR.submit = original
        _reset_download_state()


def test_a_video_held_under_any_other_source_is_a_duplicate_unless_forced():
    client = _client(authenticated=True)
    _reset_download_state()
    # Filed under a music-video artist; the click comes from a channel.
    state.write_json(app_module.TRACKER_FILE, {'music_video_Some_Artist': [VID]}, indent=2)
    submitted, original = _no_real_downloads()
    try:
        resp = client.post('/api/download', json={'video_id': VID, 'channel_url': 'c', 'title': 't'})
        assert resp.status_code == 409
        assert resp.get_json()['reason'] == 'downloaded' and resp.get_json()['can_force'] is True
        assert not submitted
        forced = client.post('/api/download', json={'video_id': VID, 'channel_url': 'c',
                                                    'title': 't', 'force': True})
        assert forced.status_code == 200, 'a deliberate re-download must still be possible'
        assert len(submitted) == 1
    finally:
        app_module._DOWNLOAD_EXECUTOR.submit = original
        _reset_download_state()


def test_music_download_skips_a_video_we_already_have():
    client = _client(authenticated=True)
    _reset_download_state()
    state.write_json(app_module.TRACKER_FILE, {'music_video_Matchbox_20': [VID]}, indent=2)
    submitted, original = _no_real_downloads()
    try:
        resp = client.post('/api/music-videos/download',
                           json={'video_id': VID, 'title': 'x', 'artist': 'Matchbox Twenty'})
        assert resp.status_code == 409 and resp.get_json()['duplicate']
        assert not submitted
    finally:
        app_module._DOWNLOAD_EXECUTOR.submit = original
        _reset_download_state()


def test_download_all_new_skips_videos_held_elsewhere_and_queues_each_once():
    client = _client(authenticated=True)
    _reset_download_state()
    channel = 'https://www.youtube.com/@chan'
    state.write_json(app_module.CONFIG_FILE, {
        'channels': [{'url': channel, 'download_path': './downloads',
                      'plex_media_path': './downloads', 'download_mode': 'new'}],
        '_secret_key': 'k'}, indent=4)
    state.write_json(app_module.TRACKER_FILE, {'https://www.youtube.com/@other': ['aaaaaaaaaaa']}, indent=2)
    submitted, original = _no_real_downloads()
    original_listing = app_module.get_channel_videos
    app_module.get_channel_videos = lambda url: [
        {'id': 'aaaaaaaaaaa', 'title': 'held elsewhere'},
        {'id': 'bbbbbbbbbbb', 'title': 'new'},
        {'id': 'bbbbbbbbbbb', 'title': 'new, listed twice'}]
    try:
        resp = client.post('/api/channels/download-all', json={'url': channel})
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert body['started_count'] == 1, body
        assert body['skipped_count'] == 2, body
        # Pressing the button again while those are still queued queues nothing.
        again = client.post('/api/channels/download-all', json={'url': channel}).get_json()
        assert again['started_count'] == 0, again
        assert len(submitted) == 1
    finally:
        app_module._DOWNLOAD_EXECUTOR.submit = original
        app_module.get_channel_videos = original_listing
        _reset_download_state()


def test_download_all_in_all_mode_redownloads_history_but_not_in_flight():
    client = _client(authenticated=True)
    _reset_download_state()
    channel = 'https://www.youtube.com/@chan2'
    state.write_json(app_module.CONFIG_FILE, {
        'channels': [{'url': channel, 'download_path': './downloads',
                      'plex_media_path': './downloads', 'download_mode': 'all'}],
        '_secret_key': 'k'}, indent=4)
    state.write_json(app_module.TRACKER_FILE, {channel: ['ccccccccccc']}, indent=2)
    submitted, original = _no_real_downloads()
    original_listing = app_module.get_channel_videos
    app_module.get_channel_videos = lambda url: [{'id': 'ccccccccccc', 'title': 'have it'}]
    try:
        first = client.post('/api/channels/download-all', json={'url': channel}).get_json()
        assert first['started_count'] == 1, 'mode "all" is documented as ignoring history'
        second = client.post('/api/channels/download-all', json={'url': channel}).get_json()
        assert second['started_count'] == 0, 'a second press queued the same video again'
    finally:
        app_module._DOWNLOAD_EXECUTOR.submit = original
        app_module.get_channel_videos = original_listing
        _reset_download_state()


def test_files_already_on_disk_count_as_duplicates():
    import dedupe
    import library
    saved = dict(library._KNOWN_IDS)
    library._KNOWN_IDS.update({'ids': frozenset({'zzzzzzzzzzz'}), 'scanned': True})
    _reset_download_state()
    try:
        assert dedupe.find_existing('zzzzzzzzzzz') == 'on_disk'
        assert dedupe.find_existing('yyyyyyyyyyy') is None
    finally:
        library._KNOWN_IDS.update(saved)


def test_library_scan_extracts_video_ids_from_filenames():
    import library
    pattern = library._VIDEO_ID_TAIL_RE
    assert pattern.search('Rick Astley - Never Gonna Give You Up-dQw4w9WgXcQ').group(1) == 'dQw4w9WgXcQ'
    assert pattern.search('Weird Title With Spaces') is None
    assert pattern.search('short-id') is None



# ---------------------------------------------------------------------------
# v1.14.0 duplicate-file cleanup routes
# ---------------------------------------------------------------------------

def _duplicate_library():
    root = tempfile.mkdtemp(prefix='vidshelf-duproutes-')
    paths = []
    for artist, age in (('One', 9), ('Two', 1)):
        folder = os.path.join(root, artist)
        os.makedirs(folder)
        path = os.path.join(folder, 'Song-aaaaaaaaaaa.mp4')
        with open(path, 'wb') as fh:
            fh.write(b'x' * 10)
        when = time.time() - age * 86400
        os.utime(path, (when, when))
        paths.append(path)
    return root, paths


def test_duplicate_cleanup_previews_then_deletes_only_what_was_previewed():
    client = _client(authenticated=True)
    root, (keep, extra) = _duplicate_library()
    original = app_module._gather_media_roots
    app_module._gather_media_roots = lambda cfg: [root]
    try:
        # Refuses without the explicit confirm, and a preview deletes nothing.
        assert client.post('/api/duplicates/apply', json={}).status_code == 400
        preview = client.get('/api/duplicates/plan').get_json()
        assert preview['candidate_count'] == 1 and preview['plan_id']
        assert os.path.exists(extra), 'a preview deleted something'
        assert preview['groups'][0]['keep']['name'] == 'Song-aaaaaaaaaaa.mp4'

        # A plan id that does not match the current library deletes nothing.
        stale = client.post('/api/duplicates/apply',
                            json={'confirm': 'DELETE', 'plan_id': 'not-the-plan'})
        assert stale.status_code == 409 and stale.get_json()['stale']
        missing = client.post('/api/duplicates/apply', json={'confirm': 'DELETE'})
        assert missing.status_code == 409, 'apply must require the plan_id from a preview'
        assert os.path.exists(extra)

        done = client.post('/api/duplicates/apply',
                           json={'confirm': 'DELETE', 'plan_id': preview['plan_id']})
        body = done.get_json()
        assert done.status_code == 200 and body['success'] and body['deleted_count'] == 1, body
        assert os.path.exists(keep) and not os.path.exists(extra)
    finally:
        app_module._gather_media_roots = original
        shutil.rmtree(root, ignore_errors=True)


def test_duplicate_cleanup_notices_when_the_library_changed_after_the_preview():
    client = _client(authenticated=True)
    root, (keep, extra) = _duplicate_library()
    original = app_module._gather_media_roots
    app_module._gather_media_roots = lambda cfg: [root]
    try:
        preview = client.get('/api/duplicates/plan').get_json()
        folder = os.path.join(root, 'Three')
        os.makedirs(folder)
        with open(os.path.join(folder, 'Song-aaaaaaaaaaa.mp4'), 'wb') as fh:
            fh.write(b'x')
        resp = client.post('/api/duplicates/apply',
                           json={'confirm': 'DELETE', 'plan_id': preview['plan_id']})
        assert resp.status_code == 409 and resp.get_json()['stale']
        assert os.path.exists(extra), 'deleted files the person never saw in the preview'
    finally:
        app_module._gather_media_roots = original
        shutil.rmtree(root, ignore_errors=True)



def _merge_library():
    root = tempfile.mkdtemp(prefix='vidshelf-mergeroutes-')
    for folder, name in (('The_Raconteurs', 'The Raconteurs - Steady-aaaaaaaaaaa.mp4'),
                         ('The_Raconteurs', 'The Raconteurs - Level-bbbbbbbbbbb.mp4'),
                         ('The_Racontuers', 'The Racontuers - Broken Boy-ccccccccccc.mp4'),
                         ('Weezer', 'Weezer - Buddy Holly-ddddddddddd.mp4')):
        os.makedirs(os.path.join(root, folder), exist_ok=True)
        with open(os.path.join(root, folder, name), 'wb') as fh:
            fh.write(b'x' * 10)
    return root


def test_artist_merge_previews_then_merges_only_what_was_previewed_and_rekeys_the_tracker():
    client = _client(authenticated=True)
    root = _merge_library()
    original_root, original_follow = app_module._music_root, app_module._merge_plex_followup
    app_module._music_root = lambda cfg=None: root
    app_module._merge_plex_followup = lambda *a, **k: {'configured': False}
    state.write_json(app_module.TRACKER_FILE,
                     {'music_video_The_Racontuers': ['ccccccccccc'],
                      'music_video_The_Raconteurs': ['aaaaaaaaaaa', 'bbbbbbbbbbb']}, indent=2)
    try:
        preview = client.get('/api/artists/merge/plan').get_json()
        assert len(preview['groups']) == 1
        group = preview['groups'][0]
        assert os.path.isdir(os.path.join(root, 'The_Racontuers')), 'a preview moved something'
        pick = {'id': group['id'], 'keep': group['keep'], 'fingerprint': group['fingerprint']}

        # Needs the explicit confirm and a selection.
        assert client.post('/api/artists/merge/apply', json={'merges': [pick]}).status_code == 400
        assert client.post('/api/artists/merge/apply', json={'confirm': 'MERGE', 'merges': []}).status_code == 400
        # A fingerprint that is not the one previewed merges nothing.
        stale = client.post('/api/artists/merge/apply',
                            json={'confirm': 'MERGE', 'merges': [dict(pick, fingerprint='nope')]})
        assert stale.status_code == 409 and stale.get_json()['stale']
        assert os.path.isdir(os.path.join(root, 'The_Racontuers'))

        done = client.post('/api/artists/merge/apply', json={'confirm': 'MERGE', 'merges': [pick]})
        body = done.get_json()
        assert done.status_code == 200 and body['success'] and body['moved_count'] == 1, body
        assert not os.path.exists(os.path.join(root, 'The_Racontuers'))
        assert os.path.exists(os.path.join(root, 'The_Raconteurs', 'The Raconteurs - Broken Boy-ccccccccccc.mp4'))
        assert os.path.isdir(os.path.join(root, 'Weezer')), 'an unrelated artist was touched'

        # The id is now filed under the surviving artist, so a repeat download cannot be
        # sent back to the misspelled folder.
        tracked = state.read_json(app_module.TRACKER_FILE)
        assert 'music_video_The_Racontuers' not in tracked
        assert set(tracked['music_video_The_Raconteurs']) == {'aaaaaaaaaaa', 'bbbbbbbbbbb', 'ccccccccccc'}
        assert app_module.source_holding_video('ccccccccccc') == 'music_video_The_Raconteurs'
    finally:
        app_module._music_root, app_module._merge_plex_followup = original_root, original_follow
        shutil.rmtree(root, ignore_errors=True)


def test_title_fix_routes_need_plex_an_explicit_confirm_and_a_selection():
    client = _client(authenticated=True)
    assert client.get('/api/plex/titles/plan').status_code == 400          # Plex not configured in the test config
    item = {'rating_key': '1', 'current': 'a', 'proposed': 'Artist - a'}
    assert client.post('/api/plex/titles/apply', json={'items': [item]}).status_code == 400
    assert client.post('/api/plex/titles/apply', json={'confirm': 'APPLY', 'items': []}).status_code == 400

    original_apply, original_cards = app_module.plex_apply_title_fixes, app_module.plex_generate_title_cards_for_all
    seen = {}
    app_module.plex_apply_title_fixes = lambda cfg, root, items: seen.setdefault('items', items) and {
        'applied': [{'from': 'a', 'to': 'Artist - a'}], 'failed': [], 'skipped': [], 'error': None}
    app_module.plex_generate_title_cards_for_all = lambda *a, **k: []
    try:
        done = client.post('/api/plex/titles/apply', json={'confirm': 'APPLY', 'items': [item]})
        assert done.status_code == 200 and done.get_json()['success'], done.get_json()
        assert seen['items'] == [item]
    finally:
        app_module.plex_apply_title_fixes, app_module.plex_generate_title_cards_for_all = original_apply, original_cards


def test_fanart_key_is_validated_saved_cleared_and_never_returned_to_the_browser():
    client = _client(authenticated=True)
    key = 'abcdef0123456789abcdef0123456789'
    assert client.post('/api/artwork/fanart', json={'api_key': 'has spaces!'}).status_code == 400
    assert client.post('/api/artwork/fanart', json={'api_key': 'short'}).status_code == 400

    saved = client.post('/api/artwork/fanart', json={'api_key': key}).get_json()
    assert saved['success'] and saved['key_set']
    assert client.get('/api/artwork/fanart').get_json() == {'key_set': True}

    # The raw config editor must not receive it, and must not lose it on a round trip.
    got = client.get('/api/config').get_json()
    assert 'fanarttv_api_key' not in got['artwork_sync'] and got['artwork_sync']['fanarttv_api_key_set'] is True
    assert key not in client.get('/api/config').get_data(as_text=True)
    assert client.post('/api/config', json=got).status_code == 200
    assert client.get('/api/artwork/fanart').get_json() == {'key_set': True}, 'a round trip dropped the key'
    assert 'fanarttv_api_key_set' not in app_module.load_config()['artwork_sync'], 'the marker was persisted'

    original = app_module.test_fanarttv_key
    seen = []
    app_module.test_fanarttv_key = lambda k: seen.append(k) or (True, 'Fanart.tv accepted the key.')
    try:
        assert client.post('/api/artwork/fanart/test', json={}).get_json()['ok'] is True      # tests the saved key
        client.post('/api/artwork/fanart/test', json={'api_key': 'typedkey' + '2' * 20})        # tests what is typed
        assert seen == [key, 'typedkey' + '2' * 20]
    finally:
        app_module.test_fanarttv_key = original

    assert client.post('/api/artwork/fanart', json={'api_key': ''}).get_json()['key_set'] is False
    assert client.get('/api/artwork/fanart').get_json() == {'key_set': False}
    assert client.post('/api/artwork/fanart/test', json={}).get_json()['ok'] is False       # nothing to test


def test_overview_status_is_cheap_and_shaped_for_the_overview_page():
    client = _client(authenticated=True)
    body = client.get('/api/overview/status').get_json()
    assert set(body['downloads']) == {'active', 'queued', 'failed'}
    assert all(isinstance(v, int) for v in body['downloads'].values())
    assert 'enabled' in body['monitor'] and 'last_run' in body['monitor']
    assert body['update']['available'] in (True, False)
    assert _client(authenticated=False).get('/api/overview/status').status_code in (302, 401)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
    failures = 0
    for test in tests:
        try:
            test()
        except AssertionError as exc:
            failures += 1
            print(f'FAIL  {test.__name__}: {exc}')
        else:
            print(f'ok    {test.__name__}')
    print(f'\n{len(tests) - failures}/{len(tests)} passed')
    return 1 if failures else 0


if __name__ == '__main__':
    try:
        code = main()
    finally:
        os.chdir(_ORIGINAL_CWD)
        shutil.rmtree(_WORK, ignore_errors=True)
    sys.exit(code)
