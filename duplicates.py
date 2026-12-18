"""Find and remove duplicate copies of the same video already on disk.

dedupe.py stops NEW duplicates. This cleans up the ones that already exist -- the
same YouTube video downloaded twice, into two artist folders, two channels, or twice
into one. Like retention.py it deletes media, so it is built the same way:

- **Plan first, always.** `plan()` computes what would go and deletes nothing;
  `apply()` only acts on a plan handed to it.
- **Only provable duplicates.** Two files are the same video only when the YouTube id
  in their filename (`Title-<11 chars>.mp4`, the name yt-dlp writes) is equal. Files
  with no id in the name are never candidates: a similar title proves nothing.
- **One copy always survives.** Each group keeps exactly one file, chosen by an
  explicit, visible policy; the rest are the candidates. There is no setting under
  which every copy of a video is deleted, and `apply()` re-checks that the keeper is
  still on disk immediately before removing anything it was kept for.
- **Only video files.** Artwork, metadata and everything else are untouched.
- **A suspect root is skipped**, exactly as retention does, for the same documented
  reason: deleting based on what a wrongly-mounted volume contains is unrecoverable.
- **Same file reached twice is not a duplicate.** Overlapping roots (a channel folder
  inside the base path) or hard links resolve to one real file and are collapsed
  before grouping, so a file can never be planned for deletion against itself.
- **The apply must match the preview.** `plan_id` is a hash of exactly which files
  would be deleted; if the library changed between preview and apply the ids differ
  and nothing is deleted.

## Which copy is kept

`oldest` (default) keeps the earliest-modified file. The original is the one Plex has
watch history, collections and artwork attached to; a re-download is the newer one.
`newest` and `largest` exist because that rule is wrong in one real case: a file
that retention/conversion rewrote in place has a *new* mtime, so the original,
unconverted copy can be the older one. The preview names both files so the choice is
checked by a person before anything is deleted.

## Why the download tracker is never touched

Same reason as retention.py: the tracker records "we have downloaded this", not "the
file is here". Removing an entry would make the monitor fetch the video again -- the
opposite of the point. Files go; tracker entries stay.
"""

import hashlib
import os
import time

import retention
from library import _VIDEO_ID_TAIL_RE

POLICIES = ('oldest', 'newest', 'largest')
DEFAULT_POLICY = 'oldest'

# One apply never deletes more than this; the plan reports how many remain and the
# next preview picks them up. Same figure and same reasoning as retention: a huge
# batch is more likely a misconfiguration than an intention.
SAFETY_MAX_DELETIONS = 200


def _video_id(name):
    match = _VIDEO_ID_TAIL_RE.search(os.path.splitext(name)[0])
    return match.group(1) if match else None


def _scan_root(root):
    """(files, error) for one root. Each file: path, size, mtime, identity."""
    if not root or not os.path.isdir(root):
        return [], f'Not a directory: {root}'
    try:
        top = sorted(os.listdir(root))
    except OSError as exc:
        return [], f'Cannot read: {exc}'
    if not any(not e.startswith('.') and os.path.isdir(os.path.join(root, e)) for e in top):
        # An empty root is far more likely an unmounted volume than a genuinely
        # empty library -- see retention.py.
        return [], ('No artist folders found - refusing to scan this root. This usually '
                    'means the volume is not mounted where it should be; check '
                    '`docker exec vidshelf df -h`.')

    files = []
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            if not name.lower().endswith(retention.VIDEO_EXTENSIONS):
                continue
            vid = _video_id(name)
            if not vid:
                continue
            full = os.path.join(dirpath, name)
            try:
                st = os.stat(full)
                real = os.path.realpath(full)
            except OSError:
                continue
            files.append({
                'path': full, 'real': os.path.normcase(real), 'name': name, 'video_id': vid,
                'artist': os.path.relpath(dirpath, root).split(os.sep)[0]
                          if os.path.normpath(dirpath) != os.path.normpath(root) else '',
                'root': root, 'size_bytes': st.st_size, 'modified_at': st.st_mtime,
                # Hard links / same inode. 0 means the filesystem does not report one
                # (some CIFS mounts, Windows), in which case it is not used.
                'inode': (st.st_dev, st.st_ino) if st.st_ino else None,
            })
    return files, None


def _rank(policy):
    """Sort key: the file that sorts FIRST is the one kept."""
    if policy == 'newest':
        return lambda f: (-f['modified_at'], f['path'])
    if policy == 'largest':
        return lambda f: (-f['size_bytes'], f['modified_at'], f['path'])
    return lambda f: (f['modified_at'], -f['size_bytes'], f['path'])


def _collapse_same_file(files):
    """Drop entries that are the same physical file reached more than once."""
    seen, out = set(), []
    for f in files:
        keys = {f['real']} | ({f['inode']} if f['inode'] else set())
        if seen & keys:
            continue
        seen |= keys
        out.append(f)
    return out


def plan(roots, policy=DEFAULT_POLICY):
    """Work out which files would be removed. Deletes nothing."""
    if policy not in POLICIES:
        policy = DEFAULT_POLICY
    result = {
        'policy': policy, 'roots': [], 'groups': [], 'candidates': [],
        'duplicate_groups': 0, 'candidate_count': 0, 'total_bytes': 0,
        'files_with_ids': 0, 'remaining': 0, 'error': None, 'planned_at': time.time(),
    }

    all_files, ok = [], 0
    for root in roots or []:
        files, error = _scan_root(root)
        result['roots'].append({'root': root, 'files': len(files), 'error': error})
        if error is None:
            ok += 1
            all_files.extend(files)

    if not roots:
        result['error'] = 'No media roots configured'
        return result
    if ok == 0:
        details = '; '.join(f"{r['root']}: {r['error']}" for r in result['roots'])
        result['error'] = f'No media root could be scanned. {details}'
        return result

    by_id = {}
    for f in _collapse_same_file(all_files):
        by_id.setdefault(f['video_id'], []).append(f)
    result['files_with_ids'] = sum(len(v) for v in by_id.values())

    key = _rank(policy)
    groups = []
    for vid, members in sorted(by_id.items()):
        if len(members) < 2:
            continue
        members.sort(key=key)
        keeper, losers = members[0], members[1:]
        groups.append({'video_id': vid, 'keep': keeper, 'remove': losers})

    result['duplicate_groups'] = len(groups)
    flat = [(g['video_id'], g['keep'], loser) for g in groups for loser in g['remove']]
    total = len(flat)
    batch = flat[:SAFETY_MAX_DELETIONS]
    result['remaining'] = total - len(batch)

    kept_groups = {}
    for vid, keeper, loser in batch:
        loser = dict(loser, keeper_path=keeper['path'], keeper_size=keeper['size_bytes'])
        result['candidates'].append(loser)
        result['total_bytes'] += loser['size_bytes']
        kept_groups.setdefault(vid, {'video_id': vid, 'keep': keeper, 'remove': []})['remove'].append(loser)
    result['groups'] = list(kept_groups.values())
    result['candidate_count'] = len(result['candidates'])
    result['plan_id'] = plan_id(result['candidates'])
    return result


def plan_id(candidates):
    """Stable fingerprint of exactly which files (and which survivors) a plan covers."""
    digest = hashlib.sha256()
    for c in sorted(candidates, key=lambda c: c['path']):
        digest.update(f"{c['path']}|{c['keeper_path']}|{c['size_bytes']}|{c['modified_at']}\n".encode('utf-8'))
    return digest.hexdigest()[:16]


def apply(plan_result):
    """Delete the duplicate files in a plan. Returns what actually happened."""
    outcome = {'deleted': [], 'failed': [], 'skipped': [], 'freed_bytes': 0, 'error': None}
    if not plan_result:
        outcome['error'] = 'No plan supplied'
        return outcome
    if plan_result.get('error'):
        outcome['error'] = f"Refusing to apply a plan that reported: {plan_result['error']}"
        return outcome

    for victim in plan_result.get('candidates', []):
        path, keeper = victim.get('path'), victim.get('keeper_path')
        # The survivor must exist right now, and must not be the file being removed.
        if not keeper or os.path.normcase(os.path.realpath(keeper)) == os.path.normcase(os.path.realpath(path)):
            outcome['skipped'].append({'path': path, 'reason': 'keeper is the same file'})
            continue
        if not os.path.isfile(keeper):
            outcome['skipped'].append({'path': path, 'reason': 'the copy to keep is missing'})
            continue
        try:
            os.remove(path)
            outcome['deleted'].append(path)
            outcome['freed_bytes'] += victim.get('size_bytes', 0)
        except OSError as exc:
            outcome['failed'].append({'path': path, 'error': str(exc)})
    return outcome
