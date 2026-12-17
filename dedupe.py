"""One answer to "should we download this video?", shared by every entry point.

Before v1.13.0 each route decided for itself, and most did not decide at all:

* `/api/download` (the per-video button) checked nothing. Click twice, or click while
  the monitor had the same video queued, and it downloaded twice.
* `/api/music-videos/download` only used the tracker to pick an artist folder; it
  never skipped a video it already had.
* The channel monitor and "Download All (new)" asked "do we have it *under this
  channel*?". A video held under another channel, or under a music-video artist key,
  looked new and was fetched again.
* Nothing looked at downloads already queued or running, so a double-clicked
  "Download All", or a monitor tick landing while the previous one was still draining,
  queued the same videos again.

A YouTube video id is globally unique, so none of those questions depends on *where*
we filed it. Three independent sources can say "we already have this":

``in_progress``  a queued/downloading/converting entry for that id exists. This is
                 never overridden: two simultaneous fetches of one file can only
                 collide.
``downloaded``   the tracker holds the id under ANY channel or artist key.
``on_disk``      a file named ``...-<id>.<ext>`` exists in a media root (from the
                 library scan's cache). Catches a lost or reset tracker, and files
                 that were never tracked. Best effort: it reads the cached scan and
                 never triggers a walk of the NAS itself.

``downloaded`` and ``on_disk`` can be overridden with ``force`` for a deliberate
manual re-download (a pruned video, a corrupt file). Retention deletes files but
keeps the tracker on purpose, so "downloaded" does not mean "the file is still there".

The check and the queueing happen under one lock. queue_download() registers the
entry synchronously, so the next caller's check sees it; without the lock two
requests arriving together would both pass the check.
"""

import threading

import downloader
import library
import tracker

IN_PROGRESS = 'in_progress'
DOWNLOADED = 'downloaded'
ON_DISK = 'on_disk'

_LOCK = threading.Lock()


class Snapshot:
    """The three sources read once, so a loop over many videos does not re-read the
    tracker file and the downloads list for every candidate."""

    def __init__(self):
        self.tracked = set()
        for ids in (tracker.load_downloaded_tracker() or {}).values():
            self.tracked.update(ids)
        self.in_flight = set()
        for entry in downloader.get_active_downloads() or []:
            if entry.get('status') in downloader.IN_FLIGHT_STATUSES and entry.get('video_id'):
                self.in_flight.add(entry['video_id'])
        self.on_disk = library.known_video_ids()

    def reason(self, video_id):
        """Why we should not download this, or None if it is genuinely new."""
        if video_id in self.in_flight:
            return IN_PROGRESS
        if video_id in self.tracked:
            return DOWNLOADED
        if video_id in self.on_disk:
            return ON_DISK
        return None


def find_existing(video_id):
    """Reason string (IN_PROGRESS / DOWNLOADED / ON_DISK) or None."""
    return Snapshot().reason(video_id)


MESSAGES = {
    IN_PROGRESS: 'is already queued or downloading',
    DOWNLOADED: 'has already been downloaded',
    ON_DISK: 'already exists in your library',
}


def describe(reason, title=None):
    """Human sentence for an API error or toast."""
    subject = f'"{title}"' if title else 'This video'
    return f'{subject} {MESSAGES.get(reason, "is a duplicate")}.'


def queue_unless_duplicate(video_id, title, channel_url, final_path=None,
                           force=False, ignore_history=False):
    """Queue a download unless we already have or are fetching the video.

    Returns ``(download_id, None)`` when queued, or ``(None, reason)`` when skipped.

    ``force`` / ``ignore_history`` bypass DOWNLOADED and ON_DISK only; IN_PROGRESS
    always wins. ``force`` is a person asking to re-download; ``ignore_history`` is
    the manual "Download All" mode that means "regardless of what we have". They are
    the same rule, named for their callers.
    """
    with _LOCK:
        reason = find_existing(video_id)
        if reason == IN_PROGRESS or (reason and not (force or ignore_history)):
            return None, reason
        return downloader.queue_download(video_id, title, channel_url,
                                         final_path=final_path), None
