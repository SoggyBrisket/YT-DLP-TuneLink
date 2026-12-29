# Signing in to YouTube

Optional. Without it, search, downloads, playlists and syncing work as before. With it, TuneLink shows
your own mixes and playlists, with YouTube Music and YouTube kept apart. It only reads: nothing in your
YouTube account is changed.

## Steps for the person

There is no token to request from Google. That route (OAuth) no longer works for YouTube Music, so
TuneLink uses the sign-in your browser already has.

**Firefox, the better choice:** sign in at music.youtube.com in Firefox, then press **Use my Firefox sign-in** in TuneLink's
Settings. Nothing to copy, and it keeps working for as long as Firefox stays signed in.

**Chrome or Edge** (Firefox works this way too). This sign-in can end after some hours, days or weeks, and
then has to be done again:

1. Open a private window: Ctrl+Shift+N in Chrome and Edge.
2. Go to music.youtube.com and sign in to the one account you want.
3. Press F12, and choose the **Network** tab at the top of the panel that opens.
4. Type `browse` in that panel's filter box. Then click **Library** on the YouTube Music page.
5. A line starting with `browse` appears. Right-click it, then **Copy**, then **Copy as cURL** (any of them).
6. In TuneLink, open Settings and press **Paste and sign in**. TuneLink takes the copy straight from the
   clipboard, so it is never on the screen, and clears it from there once you are signed in.
   If you use Windows clipboard history, also delete it there: Windows key + V.
7. Close the private window without signing out. Signing out there would end TuneLink's sign-in too.

**Never paste that text anywhere else**, also not in a chat or an email. It opens your YouTube account
without your password.

## The risks

- yt-dlp's documentation warns that using an account with it can get the account banned, temporarily or
  permanently. TuneLink keeps this small by using the sign-in only when it is required (see below).
  The risk isn't zero. A second Google account avoids it, but has its own mixes.
- YouTube can end the sign-in at any time. TuneLink then says so, and you sign in again. A copied one ends
  sooner: YouTube renews part of it in the browser every few minutes, and newer Chrome on Windows can tie a
  sign-in to the browser it was made in. If it keeps ending, use Firefox.
- **Sign out** removes the sign-in from this PC. To make it useless everywhere, also remove that session at
  myaccount.google.com, under Security, Your devices.

## When the sign-in is used

| What you do | Is the sign-in used? |
|---|---|
| Start TuneLink, search, play, download, sync | Never |
| Sign in | Once, to check it and get your name |
| Open your YouTube Music or YouTube page | Only if the copy on this PC is over a day old, or missing |
| Press Refresh there | Yes |
| Open a playlist | YouTube is first asked without it, and only asked with it if the playlist is private or comes back empty |
| Open Liked Music, Liked videos, Watch later, My Mix or My Supermix | Yes, if there is no copy from the last day. These are made for you, and without the sign-in YouTube would give other songs |
| Open another mix | Asked without it first, like a playlist |

- Nothing happens at start or in the background.
- If YouTube can't be reached or asks to slow down, TuneLink does not try again with the sign-in.
- Once a copied sign-in has ended, it is only tried again if you press Refresh.
- Opening a page takes a few requests, because long lists arrive in parts.

## What each page gets

| | YouTube Music | YouTube |
|---|---|---|
| Your mixes | Mixes on the home page, such as My Supermix | Mixes on the home page, such as My Mix |
| Your playlists | The library's playlists, with Liked Music | Liked videos, Watch later and saved playlists |
| More | Other home rows, such as Listen again | |
| Read with | ytmusicapi | yt-dlp, `feed/playlists` and `feed/recommended` |

YouTube and YouTube Music share playlists, so the same one can appear under both. A mix is endless, so
TuneLink takes the first 50 songs. Songs you uploaded to YouTube Music yourself are listed, but can't be
downloaded, because downloads don't use the account.

## How it is protected (PC)

- `account.bin` beside the library is encrypted with Windows DPAPI (`core/secrets.py`). It is not in
  `library.db`, so it never syncs. For Firefox, only the fact that Firefox is used is stored.
- The last pages are kept in `account-pages.bin`, encrypted the same way: your two pages and the last 30
  playlists and mixes you opened. They never sync. Signing out deletes them, and so does a new sign-in.
- `media/account.py` refuses any request with the sign-in that isn't on a short list of reading ones.
- yt-dlp runs in `media/feed.py`, which gets the cookies through stdin, not a command line or a file.
- Reading Firefox's sign-in makes a short-lived copy of its cookie file in the temporary folder (yt-dlp
  does this), which is deleted straight away.
- Errors from ytmusicapi can contain whole answers, so only their type and place are logged.

## For the phone

The phone runs the same Python (`media/account.py`, `saved_pages.py`, `feed.py`, `pages.py`, `service.py`)
in one helper process. It loads on Python 3.12 on Linux with only ytmusicapi, requests and yt-dlp, all pure Python.

    account = Account(store, pages=pages_store, feed=feed_in_process)

- `feed_in_process` runs yt-dlp inside the helper, so the cookies never touch a file or a second process.
- `store` keeps the sign-in: `load() -> bytes | None`, `save(bytes)`, `clear()` (see `SecretStore`).
  Encrypt with an Android Keystore key, in a file excluded from backup and device transfer
  (`dataExtractionRules`). `clear` deletes both. If it can't be opened, raise `secrets.Unreadable`.
- `pages_store` is a second one of the same kind, for the last pages. Without it they are forgotten when the
  helper ends, and every start of the app would use the sign-in again. Encrypt it and exclude it from backup in
  the same way. It can reach a few megabytes. `sign_out()` clears both.
- The rules in "When the sign-in is used" hold on the phone too. Show `saved_home(source)` or `saved_page(card)`
  first; both answer at once, with `content` and `at`, the time it was read. Then call `home(source)` or
  `open(card)`, which ask YouTube only if that copy is over a day old. Pass `refresh=True` only when the person
  presses Refresh. Never call them at start, from a background job or a notification.
- The phone keeps its own copies. They don't come from the PC.
- `stop()` ends only separate programs. To cancel a page on the phone, ignore its answer or end the helper.
- The sign-in passes between Kotlin and the helper as a message. Keep those messages out of logcat, also when
  something fails.

**Signing in, recommended:** open the YouTube Music sign-in in a WebView on the phone, take
`CookieManager.getCookie("https://music.youtube.com")` when it contains `__Secure-3PAPISID`, and pass that text
to `account.sign_in(...)`, which accepts bare cookies. Then clear the WebView's cookies without signing out, so
nothing else renews the same sign-in. Google may refuse to sign in inside a WebView, so try this before
building on it. If it is refused, the phone works without an account.

**Not recommended: taking the sign-in from the PC.** The link is encrypted, so the transfer itself would be
safe. But a sign-in is worth as much as a password, and a second copy means that a lost phone opens the
account. Both devices would also use one sign-in, whose short-lived parts are renewed: people report that two
users of one sign-in can end it for each other. Whether Google ends it for being used on two devices is not
documented, and not tested here. So each device signs in for itself, and the link never carries it.

## Not proven yet

The parsing, storage and error handling are tested with made-up
answers in YouTube's form, run through the real ytmusicapi and yt-dlp. DPAPI was tried with the official
Windows Python under Wine. Not tried: a real account, a real copy from a browser, reading a real Firefox,
how YouTube answers an ended sign-in, how
long a copied sign-in lasts, opening a YouTube mix, and signing in inside a WebView.

## Check on the PC

1. Settings, sign in with the steps above. Your account name should appear.
2. Open YouTube Music's page: are your mixes and playlists there? Open one of each, and play a song.
3. Do the same on YouTube's page.
4. Open the lists made for you: Liked Music and My Supermix under YouTube Music, and Liked videos, Watch later
   and My Mix under YouTube. Compare the first few songs with the same list in your browser. Mixes change, so
   they only have to be your kind of music, not the same songs. Also open one playlist you know is private.
5. Close TuneLink and start it again. You should still be signed in. Look again the next day: a sign-in
   copied from Chrome may have ended by then.
6. Open the same pages again. They should appear at once, with the time they were read. Press Refresh, and
   that time should change.
7. Sign out. The pages should be gone, and search should still work.
