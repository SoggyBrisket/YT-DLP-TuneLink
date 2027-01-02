# Library data model

Both devices keep a full copy and can change it while apart. Reference code: `pc/src/tunelink/core`.

## Records

| kind | id | fields |
|---|---|---|
| `track` | `yt:<video id>` or `file:<sha256>` | `title`, `artists` (list), `album`, `duration_ms`, `thumbnail_url`, `year` |
| `playlist` | UUID | `name`, `excluded` (true or false; missing means false) |
| `item` (a song in a playlist) | UUID | `playlist_id`, `track_id`, `rank` |
| `vote` (one like or dislike) | UUID | `track_id`, `points` |

Keep fields you don't know: a newer version of the app may have written them.

Each record also carries:

    stamp    [hlc, actor]      when its fields were last edited
    writes   {actor: seq}      newest write by each actor
    seen     {actor: seq}      everything the deleting devices knew about
    changes  {actor: seq}      newest change of any kind, used to pick what to send

- An **actor** is a random id for one device's copy of the library. It counts its changes: `seq`.
- A device's **version vector** `vv` is `{actor: highest seq applied}`.
- **hlc** is `max(last hlc + 1, clock in ms << 16)`. Receiving a record raises "last hlc" to it.

## Operations

- **Write**: next seq into `writes` and `changes`, new stamp, new fields.
- **Touch**: next seq into `writes` and `changes` only. It means "still in use".
- **Amend** (tracks only): next seq into `changes` only, new stamp, and values for fields that are missing
  or empty. For details found later, such as the album. It never replaces a value, and never brings back a
  song that another device deleted. `year` is written only when it is known.
- **Delete**: next seq into `changes`, and `seen = max(seen, own vv)`.
- **Alive** when some `writes[a] > seen[a]`.

Adding or moving an item also touches its playlist and its track. Removing a track deletes its items.
Deleting a playlist leaves its items, so it can come back whole.

### Sync deletes no song

When a merge would make a track dead that was alive here, the device keeps it, and the entries that the same
merge removed with it. The records merge as always, so they stay dead everywhere and the device that deleted
the song never gets it back; only what this device shows differs. That is noted in `kept (kind, id, hidden)`,
which is never synced. A kept record counts as alive in everything this device shows, with these differences:

- **Touch** writes nothing, so using the song here doesn't bring it back where it was deleted.
- **Delete** writes nothing and sets `hidden`.
- A record that becomes alive again, because someone added the song again, leaves `kept`.

A playlist entry is shown only where its song is. A device that never had the song doesn't get it. Deleting
a playlist, and removing a song from one, sync as before. A version before this one still removes a song that
was deleted elsewhere.

## Merging

For each record: keep the fields with the larger `stamp`, and take the maximum per actor of `writes`,
`seen` and `changes`. Then `vv = max(vv, sender's vv)`. Apply a batch in one transaction or not at all.
Refuse a batch whose `vv` does not cover the `changes` of its own records.

## Restored backups

A library put back from a backup would use its old numbers again for new changes, and hide edits. Marks
show that it happened.

- A **mark** is 16 lowercase hex digits (8 random bytes). A device picks one each time it opens its
  library. Its first change after that adds a row to its **runs**: `(first seq, mark)`. The mark of its own
  change `n` is that of the last run starting at or before `n`. Never prune the runs.
- For every other actor, keep one mark: that of the change its `vv` entry names.
- `marks` is `{actor: mark}` for the entries of `vv` that have one. It always travels with its `vv`, and
  both are read in one transaction.
- When merging, the mark goes with the larger `vv` entry, also when that side has none. If the entries are
  equal, keep your own mark, or take the sender's if you have none.

Before answering or merging, look up your own actor in the peer's `vv` and `marks`. Your library was
restored if the peer's number `n` is

- higher than your own `vv` entry, or
- above 0 and comes with a mark that is not your mark of change `n`. Having no mark for `n` counts as different.

Then recover, in one transaction:

1. Remember which records are alive.
2. Remove the old actor from your `vv`, and from `writes`, `seen` and `changes` of every record.
3. Take a new actor id and empty the runs.
4. Touch every record from step 1. For every other record that step 2 changed, take the next seq into
   `changes` only.

If this happens while merging, drop the batch and ask again with the new `vv`. Nothing the peer has is
lost, and nothing changed since the restore is lost, except that a deleted song may come back if the
old actor had written its record.

| Who has marks | Result |
|---|---|
| Both | A restore is noticed however many changes came after it |
| One side, or neither | Only the number is compared, so a restore that has since made more changes than it lost goes unnoticed |
| A library from before marks | Starts with no runs and no marks, and needs no other step. Its older changes have no mark |
| A backup from before marks | Noticed, if the peer has a mark for a change made after the upgrade |

Known limit: with three or more devices, two of them can hold different changes under one number if the
restored device syncs with a device that had seen less of its history before one that had seen more.

## Backup files

A file the person saves and can bring back on any PC or phone. It is not a copy of the library's database, so
nothing under "Restored backups" applies to it. UTF-8 JSON, at most 64 MB:

    {"tunelink_backup": 1, "from": "pc" or "phone", "made_at": ms,
     "records": [{"kind", "id", "fields", "stamp"}, ...],
     "settings": {name: value}, "channels": [podcast channels, from a PC only]}

- `records` are all alive ones. `writes`, `seen`, `changes`, actor and version vector stay out.
- **Never in the file**: the YouTube sign-in, link keys and paired devices, the network and Wi-Fi switches,
  plugins and what they may do, searches, songs that were only played. Audio, covers and lyrics aren't in it either.
- Refuse a file with a higher number than you know, and the whole file if any record breaks a limit below.
- Bringing back is a change made on this device. For each record, tracks and playlists first:
  1. Alive here: leave it as it is.
  2. Deleted here: **touch** it, so it keeps this library's fields.
  3. Unknown here: save it with the next seq in `writes` and `changes`, and with the **stamp from the file**, so
     that newer edits on other devices win. Lower a stamp from the future to the current time.
  Leave out an item whose playlist or track is not alive afterwards. An item that comes back touches both.
- Settings count only for the kind of device that wrote them, and only where nothing was chosen here yet.
  Check each like any other input.

So nothing here is removed or replaced. What was deleted since the backup comes back, on synced devices too.

## Limits

Refuse a whole batch if any record breaks one of these.

| What | Limit |
|---|---|
| `fields` of one record | 16 KiB (16,384 bytes) as compact UTF-8 JSON |
| Record id | 1 to 128 characters |
| Actor name in a version vector | 1 to 64 characters |
| Actors in one version vector | 256 |
| `marks` | only actors that are in its `vv`, 16 lowercase hex digits each |
| `seq` and `hlc` | whole numbers from 0 to below 2^62 |
| `points` of a vote | whole number from -100 to 100 |

## Scores

A song's score is never stored or sent. It is worked out from its votes:

    score = 0
    for each alive vote on the track, ordered by stamp, then by record id:
        score = min(100, max(-100, score + points))

- **Like** writes a new vote with `points` 10, **dislike** one with -10. Always a new UUID. Never edit a vote.
- If the vote would leave the score as it is (a like at 100, a dislike at -100), write nothing.
- Only a song in the library can be voted on. A vote does not touch the track, so it does not bring back
  a song that another device removed.
- Removing a song leaves its votes. If the song comes back, so does its score.
- Accept any whole number of `points` from -100 to 100, so the step can change without touching old votes.
- A vote may arrive for a track this device doesn't have. Keep it.

No votes means 0, so new songs and libraries from before scores need no migration. Two devices with the
same votes always show the same score, and each vote counts once however often it is synced.

## Smart shuffle

An endless list. Each next song is drawn by chance; devices share the odds, not the order.

1. Candidates: the songs in the chosen place (library or playlist) that this device can play now, each
   once, with a score above -100. The library leaves out every song of an `excluded` playlist, also if it is in
   another one too; a playlist never leaves any out. A song at -100 is never drawn. No candidates: stop and say so.
2. With `n` candidates, leave out those among the last `min(25, max(1, n // 3))` songs played. With one
   candidate, leave out nothing.
3. Give each remaining song the weight `2 ^ (score / 25)`: 16 at 100, 1 at 0, about 0.08 at -90.
4. Sort by track id (by character code). Take a random `r` from 0 up to but not including 1. Draw the first
   song whose running total of weights is greater than `r` times the sum of all weights.

Read the scores again for every draw, so a like or dislike counts from the next song on. The list of
songs played stays on the device. Both platforms must pass `protocol/score-vectors.json`.

## What this means for people

| Situation | Result |
|---|---|
| Both add songs to one playlist | Both are kept |
| Both rename a playlist | The later rename wins |
| One renames a playlist, the other switches its `excluded` | The later change wins, for both |
| One deletes a playlist, the other had added to it meanwhile | The playlist stays, complete |
| One removes a song, the other had put it in a playlist meanwhile | The song stays |
| A new, wiped or reinstalled device | Receives everything, deletes nothing |
| A library restored from an old backup | Starts as a new actor; may bring back a deleted song |
| A backup file is brought back | What is missing returns, also songs deleted since. Nothing is removed or replaced |
| One removes a song from the library, the other had it | The other keeps it. The first doesn't get it back |
| A sync would remove 3 playlists or 50 playlist entries | Stops, changes nothing, and asks |
| Both like or dislike the same song | Every vote counts once, within -100 to 100 |
| Any removal through sync | Audio files stay on the device |
| A song is saved on the phone | The PC copies its audio by itself, unless that is switched off |
| Someone deleted a song's audio file on the PC | It is copied again only when asked for |

## Ranks

Text compared by character code, using `0-9A-Za-z`, never ending in `0`. A new rank goes between its
neighbours. Two devices can pick the same rank; order those by item id. See `core/rank.py`.

## Songs from files

`file:<sha256>` is the SHA-256 of the file as it was imported, 64 lowercase hex digits. Copies have the same bytes. A song that
came from YouTube keeps its `yt:` id, also if its audio on one device comes from the person's own file.

## Kept on one device only

Songs that were only played, 15 unless the person chose another number (`docs/design.md`): they have no record at
all until they are saved. On the phone their covers go with them.

Audio files (path, size, SHA-256, type) and paired devices. Files are named by a hash of the track id.

Covers and lyrics are kept the same way, by track id. They are not records: version 0.1.0 refuses a whole
sync if it meets a kind it doesn't know. A device asks another for the ones it lacks (`docs/protocol.md`).
Their tables were added without a new `user_version`, so 0.1.0 can still open the library.

- **Cover**: JPEG, PNG or WebP, known by its first bytes, at most 512 KiB. The file is named by its own
  SHA-256, so the songs of an album share one. The phone also refuses pictures over 4,096 pixels a side.
- **Lyrics**: plain lines, or timed ones: `[mm:ss.cc]words`, with two or three digits for the minutes. At
  most 20 KiB of UTF-8, no control characters but the line end, and at least one word. `source` says who
  wrote them, at most 100 characters. Both platforms must pass `protocol/lyrics-vectors.json`.
- **Translations** of lyrics: one line for each, empty where there was nothing to translate, by track id and
  language. `mark` is the SHA-256 of "2", a line end and the words without their times, so other words need a new one,
  and another number makes all of them anew. They stay
  on the device that made them. Whether lyrics are surely English is in `protocol/lyrics-vectors.json` too.
- `extras_rev` counts up with every cover or lyrics saved, and each keeps the number it got.
- A device keeps its own cover and lyrics. Only timed lyrics replace plain ones.
- What was looked for on the web and when is remembered, so that "none" is asked again only after 30 days.
