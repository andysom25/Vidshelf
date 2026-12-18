"""Find artist folders that are really the same artist, and merge them.

The Artists list ends up with "The Raconteurs" and "The Racontuers", or "Foo Fighters"
and "Foo_Fighters", because the artist folder is named from whatever was typed into the
search box. Each spelling is its own folder and its own Plex collection, and the videos
split between them.

Built like duplicates.py and retention.py, because it moves a person's media:

- **Plan first, always.** `plan()` computes what would move and touches nothing;
  `apply()` acts only on a group the person reviewed, and refuses if that group changed
  on disk since (`fingerprint`).
- **The person decides what is "the same".** Folders are only *suggested* as one artist
  (same name ignoring case, spaces, punctuation and a leading "The"; or a close
  misspelling). Nothing is merged without an explicit choice of which folder survives.
- **Nothing is ever overwritten or deleted.** A file whose name already exists in the
  surviving folder, or whose YouTube id is already there, stays where it is and is
  reported; duplicates.py is the tool that removes those. The one exception is a file
  the app writes itself and can regenerate (artwork such as folder.jpg, and
  title-cards.json) when the survivor has its own: the stray copy is only in the way.
- **Rename, never copy.** Files move with `os.rename` inside one root, which is a
  directory-entry change on the NAS rather than a data transfer. There is deliberately
  no copy fallback: the media root is normally CIFS and copying onto it is the known
  `sendfile` trap (CLAUDE.md, gotcha #2). A rename that fails is reported and the file
  stays put.
- **A folder is removed only if it ends up empty** (`os.rmdir` refuses otherwise).
- **A suspect root is refused**, exactly as the other file-touching tools do.

## Why filenames are rewritten too

Plex collections here are *smart* collections filtered on `title contains "Artist -"`
(see REFERENCE.md), and the title comes from the filename, which starts with the artist
name the video was filed under. Moving `The Racontuers - Song-<id>.mp4` into the right
folder without renaming it would leave it outside the right collection. So the leading
artist name is rewritten to the survivor's name when (and only when) it is a spelling
of the same artist. Anything else in the name is left alone.

## Why the tracker needs re-keying (done by the caller, tracker.rekey_music_artist)

The tracker files each music video under `music_video_<Artist>`, and the download route
re-files a repeat download under whichever key already holds the id. Without re-keying,
the next download of a merged video would be sent straight back to the misspelled
artist and the fork would reappear.
"""

import difflib
import hashlib
import os
import re
import unicodedata

import retention
from artwork_sync import ARTWORK_FILES, _TITLE_CARD_STATE_FILE
from library import _VIDEO_ID_TAIL_RE
from titles import artist_to_folder, folder_to_artist

# A fuzzy match needs at least this many characters once normalised, and at least this
# similarity. Short names ("Muse", "Cake", "Yes") differ by one letter from other real
# artists, so they are only ever grouped when they are the *same* name written
# differently, never merely close.
# Files the app itself writes into an artist folder and can regenerate. When the
# surviving folder already has its own copy, the stray one is redundant; leaving it
# would pin the merged-away folder in place, so it is discarded. Anything else that
# collides is left alone and reported.
APP_OWNED_FILES = tuple(ARTWORK_FILES) + (_TITLE_CARD_STATE_FILE,)

MIN_FUZZY_LENGTH = 8
FUZZY_RATIO = 0.9


def normalize(name):
    """A comparison key: case, accents, spacing, punctuation, '&'/'and' and a leading
    'The' all ignored."""
    text = unicodedata.normalize('NFKD', name or '')
    text = ''.join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace('&', 'and')
    text = re.sub(r'[^a-z0-9]', '', text)
    if text.startswith('the') and len(text) > 3:
        text = text[3:]
    return text


def _digits(key):
    return re.findall(r'\d+', key)


def relation(a, b):
    """'same', 'similar' or None for two artist names."""
    ka, kb = normalize(a), normalize(b)
    if not ka or not kb:
        return None
    if ka == kb:
        return 'same'
    # "Blink 182" and "Blink 183" are one letter apart and different artists.
    if _digits(ka) != _digits(kb):
        return None
    if min(len(ka), len(kb)) < MIN_FUZZY_LENGTH:
        return None
    if difflib.SequenceMatcher(None, ka, kb).ratio() >= FUZZY_RATIO:
        return 'similar'
    return None


# --------------------------------------------------------------------------
# Scanning
# --------------------------------------------------------------------------

def _is_video(name):
    return name.lower().endswith(retention.VIDEO_EXTENSIONS)


def _video_id(name):
    match = _VIDEO_ID_TAIL_RE.search(os.path.splitext(name)[0])
    return match.group(1) if match else None


def _read_folder(root, folder):
    path = os.path.join(root, folder)
    files, subdirs = [], []
    try:
        for entry in sorted(os.listdir(path)):
            full = os.path.join(path, entry)
            if os.path.isdir(full):
                subdirs.append(entry)
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            files.append({'name': entry, 'size_bytes': st.st_size, 'modified_at': st.st_mtime})
    except OSError:
        pass
    return {
        'folder': folder, 'artist': folder_to_artist(folder), 'path': path,
        'files': files, 'subdirs': subdirs,
        'videos': sum(1 for f in files if _is_video(f['name'])),
        'bytes': sum(f['size_bytes'] for f in files if _is_video(f['name'])),
        'has_artwork': any(f['name'] in ARTWORK_FILES for f in files),
    }


def _scan(root):
    """(folders, error). Refuses a root that looks unmounted."""
    if not root or not os.path.isdir(root):
        return [], f'Not a directory: {root}'
    try:
        entries = sorted(e for e in os.listdir(root)
                         if not e.startswith('.') and os.path.isdir(os.path.join(root, e)))
    except OSError as exc:
        return [], f'Cannot read: {exc}'
    if not entries:
        return [], ('No artist folders found - refusing to scan this root. This usually '
                    'means the volume is not mounted where it should be; check '
                    '`docker exec vidshelf df -h`.')
    return [_read_folder(root, e) for e in entries], None


def _groups(folders):
    """Union folders that are the same artist. Returns lists of folders, 2+ each."""
    parent = list(range(len(folders)))
    reason = {}

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(folders)):
        for j in range(i + 1, len(folders)):
            rel = relation(folders[i]['artist'], folders[j]['artist'])
            if rel:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri
                reason[(i, j)] = rel

    buckets = {}
    for i in range(len(folders)):
        buckets.setdefault(find(i), []).append(i)
    out = []
    for members in buckets.values():
        if len(members) < 2:
            continue
        kinds = {reason[k] for k in reason if k[0] in members and k[1] in members}
        out.append(([folders[i] for i in members], 'same' if kinds == {'same'} else 'similar'))
    return out


def _default_keeper(members):
    """The folder most likely to be the right one: most videos, then one that already
    has artwork, then one named the way the app names folders (so future downloads
    land in it), then one that is not all-lowercase, then by name."""
    def rank(f):
        name = f['artist']
        return (-f['videos'], not f['has_artwork'], f['folder'] != artist_to_folder(name),
                name == name.lower(), f['folder'])
    return sorted(members, key=rank)[0]['folder']


def group_id(members):
    return hashlib.sha256('\n'.join(sorted(f['folder'] for f in members)).encode('utf-8')).hexdigest()[:12]


def _fingerprint(members):
    digest = hashlib.sha256()
    for f in sorted(members, key=lambda m: m['folder']):
        digest.update(f"{f['folder']}|{'|'.join(f['subdirs'])}\n".encode('utf-8'))
        for file in f['files']:
            digest.update(f"{file['name']}|{file['size_bytes']}|{file['modified_at']}\n".encode('utf-8'))
    return digest.hexdigest()[:16]


# --------------------------------------------------------------------------
# Planning a merge
# --------------------------------------------------------------------------

def _rename_for(name, source_artist, keeper_artist):
    """The filename a moved video should have. Rewrites a leading 'Artist -' only when
    that leading text is a spelling of the same artist; otherwise returns it unchanged."""
    if ' - ' not in name:
        return name
    prefix, rest = name.split(' - ', 1)
    if prefix == keeper_artist:
        return name
    if prefix.lower() == source_artist.lower() or relation(prefix, keeper_artist):
        return f'{keeper_artist} - {rest}'
    return name


def _plan_group(members, keeper_folder):
    keeper = next(f for f in members if f['folder'] == keeper_folder)
    sources = [f for f in members if f['folder'] != keeper_folder]

    taken_names = {f['name'].lower() for f in keeper['files']}
    taken_ids = {_video_id(f['name']) for f in keeper['files'] if _is_video(f['name'])} - {None}
    keeper_has = {f['name'] for f in keeper['files']}

    moves, conflicts, discards, leftovers = [], [], [], []
    for src in sources:
        for entry in src['files']:
            name = entry['name']
            is_video = _is_video(name)
            new_name = _rename_for(name, src['artist'], keeper['artist']) if is_video else name
            item = {'from_folder': src['folder'], 'name': name, 'to_name': new_name,
                    'size_bytes': entry['size_bytes'], 'renamed': new_name != name}
            if name in APP_OWNED_FILES and name in keeper_has:
                discards.append(item)
                continue
            vid = _video_id(name) if is_video else None
            if new_name.lower() in taken_names:
                conflicts.append(dict(item, reason='a file with that name is already in the surviving folder'))
            elif vid and vid in taken_ids:
                conflicts.append(dict(item, reason='that video is already in the surviving folder'))
            else:
                moves.append(item)
                taken_names.add(new_name.lower())
                if vid:
                    taken_ids.add(vid)
        for sub in src['subdirs']:
            leftovers.append({'from_folder': src['folder'], 'name': sub, 'reason': 'subfolder (left in place)'})

    return {
        'keep': keeper['folder'], 'keep_artist': keeper['artist'],
        'moves': moves, 'conflicts': conflicts, 'discards': discards, 'leftovers': leftovers,
        'sources': [s['folder'] for s in sources],
        'move_count': len(moves), 'move_bytes': sum(m['size_bytes'] for m in moves),
        'rename_count': sum(1 for m in moves if m['renamed']),
    }


def plan(root, choices=None):
    """Suggested merges under `root`. `choices` maps group id -> chosen surviving folder
    (anything else, or an invalid choice, uses the default). Moves nothing."""
    choices = choices or {}
    result = {'root': root, 'groups': [], 'error': None, 'artists_scanned': 0}
    folders, error = _scan(root)
    if error:
        result['error'] = error
        return result
    result['artists_scanned'] = len(folders)

    for members, kind in sorted(_groups(folders), key=lambda g: sorted(f['folder'].lower() for f in g[0])):
        gid = group_id(members)
        valid = {f['folder'] for f in members}
        keeper = choices.get(gid) if choices.get(gid) in valid else _default_keeper(members)
        merge = _plan_group(members, keeper)
        result['groups'].append(dict(
            merge, id=gid, kind=kind, fingerprint=_fingerprint(members),
            folders=[{'folder': f['folder'], 'artist': f['artist'], 'videos': f['videos'],
                      'bytes': f['bytes'], 'has_artwork': f['has_artwork']} for f in members],
        ))
    return result


# --------------------------------------------------------------------------
# Applying a merge
# --------------------------------------------------------------------------

def apply_group(root, group):
    """Carry out one previewed group. `group` is an entry from plan(). Returns what
    actually happened; never raises for a single file."""
    out = {'keep': group['keep'], 'keep_artist': group['keep_artist'], 'moved': [],
           'failed': [], 'discarded': [], 'removed_folders': [], 'remaining_folders': [],
           'sources': list(group['sources']), 'conflicts': list(group['conflicts'])}
    keeper_dir = os.path.join(root, group['keep'])
    if not os.path.isdir(keeper_dir):
        out['error'] = 'The folder to keep no longer exists'
        return out

    for item in group['discards']:
        path = os.path.join(root, item['from_folder'], item['name'])
        try:
            os.remove(path)
            out['discarded'].append(item['name'])
        except OSError as exc:
            out['failed'].append({'name': item['name'], 'error': str(exc)})

    for item in group['moves']:
        src = os.path.join(root, item['from_folder'], item['name'])
        dst = os.path.join(keeper_dir, item['to_name'])
        # Checked again immediately before the rename: os.rename silently replaces an
        # existing file on POSIX, and "never overwrite" is the whole safety argument.
        if os.path.lexists(dst):
            out['failed'].append({'name': item['name'], 'error': 'destination appeared since the preview'})
            continue
        try:
            os.rename(src, dst)
            out['moved'].append({'from': item['from_folder'], 'name': item['name'], 'to': item['to_name']})
        except OSError as exc:
            out['failed'].append({'name': item['name'], 'error': str(exc)})

    for folder in group['sources']:
        try:
            os.rmdir(os.path.join(root, folder))
            out['removed_folders'].append(folder)
        except OSError:
            out['remaining_folders'].append(folder)
    return out
