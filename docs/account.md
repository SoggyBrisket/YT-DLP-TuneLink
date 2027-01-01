# Signing in to YouTube

Optional. Without it, search, downloads, playlists and syncing work, except for songs that YouTube gives only to
someone who is signed in. With it, TuneLink gets those too, and shows your own mixes and playlists, with
YouTube Music and YouTube kept apart. It only reads: nothing in your
YouTube account is changed.

## Steps for the person

In Settings, press **Sign in with Google**. A small window opens with Google's own page. Sign in there, and it
closes by itself. If Firefox is on the PC, **Use my Firefox sign-in** is a second way: it uses whatever Firefox
is signed in to at music.youtube.com, for as long as that lasts.

Google sometimes asks for a recovery phone or email after signing in. If that page has no way past it, press
**Skip to YouTube Music** at the top of the window. The button appears only once Google counts you as signed in,
and leaves that page as it is. If Google really needs something first, it shows its page again.

This signs in only TuneLink. The window has a browser of its own: the account isn't added to Windows or to a browser, and the
Windows account isn't used to sign in. Google may email you about a new sign-in on Windows, which is this one.

Both can be cancelled at any time. The window closes after 15 minutes, and YouTube's answer is awaited for 45
seconds.

## Why a window, and not Google's sign-in for apps

- **OAuth**, the "TuneLink wants to access your account" page, isn't accepted by YouTube Music (ytmusicapi issue
  813, still open in December 2026) or by yt-dlp. Google's official YouTube Data API does accept it, but has no
  mixes, and everybody would need a Google Cloud project.
- **The person's own Chrome or Edge**: Windows programs can't read its cookies any more, and steering it from
  outside means switching on its debugging port, which opens it to every other program.
- **A WebView2 window**, which this is. WebView2 is the part of Edge that Windows 11 has built in, so it adds only a
  small library to the installer. Google's help page says that it may refuse to sign in inside other apps. We don't
  disguise the window as another browser. If Google shows its refusal, the window says so.

## The risks

- yt-dlp's documentation warns that using an account with it can get the account banned, temporarily or
  permanently. TuneLink keeps this small by using the sign-in only when it is required (see below).
  The risk isn't zero, and every song that is fetched with the account adds a little. A second Google account
  avoids it, but has its own mixes. Settings says this before signing in, and beside the switch for songs.
- The safest way to gather music is from public playlists: search for one, or paste its link into the search, and
  press **Download all** (on the phone, in its menu). TuneLink reads it without the account, and uses the account only for the
  songs that YouTube wants a sign-in for. A playlist of your own works like this too once it is public or unlisted.
- YouTube ends a copied sign-in after a while, because it renews parts of it in a browser all the time. So
  TuneLink keeps the window's browser, and lets it renew the sign-in when YouTube says it has ended (see below).
  Google can still ask for the person at any time. TuneLink then says so, and you sign in again.
- Google can tie a sign-in to one browser on one PC (Device Bound Session Credentials, recognised by the cookies
  `__Secure-1PSIDRTS` and `__Secure-3PSIDRTS`). TuneLink's requests come from outside its window's browser, so such
  a sign-in ends for them after minutes or hours. Other music apps found the same (ytm-rs pull request 30, sonora
  pull request 2681). So the window switches that part of WebView2 off (`OPTIONS` in `ui/webview2.py`) and gets the
  ordinary sign-in that Firefox gets. The price: if somebody stole the cookies from this PC, they would work
  elsewhere too, as with Firefox. They are stored encrypted for this Windows user. A tied sign-in from an older
  version can't be changed: sign out and in once. Settings says so.
- **Sign out** removes the sign-in from this PC. To make it useless everywhere, also remove that session at
  myaccount.google.com, under Security, Your devices.

## When the sign-in is used

| What you do | Is the sign-in used? |
|---|---|
| Start TuneLink, search, sync | Never |
| Play or download a song | YouTube is always asked without it first. Only if it answers that it wants a sign-in for that song, it is asked once more with it |
| New podcast episodes | Never by themselves. If YouTube wants a sign-in for one, it has the button **Use my account**, which uses it for that episode once |
| Download an album, a playlist or an artist | One song at a time, each by the same rule as a single song. The list says so before it starts |
| Sign in | Once, to check it and get your name |
| Open your YouTube Music or YouTube page | Only if the copy on this PC is over a day old, or missing |
| Press Refresh there | Yes |
| Open a playlist | YouTube is first asked without it, and only asked with it if the playlist is private or comes back empty |
| Open Liked Music, Liked videos, Watch later, My Mix or My Supermix | Yes, if there is no copy from the last day. These are made for you, and without the sign-in YouTube would give other songs |
| Open another mix | Asked without it first, like a playlist |

- Nothing happens at start or in the background.
- If YouTube can't be reached or asks to slow down, TuneLink does not try again with the sign-in.
- Songs use the sign-in one at a time, and at most 30 times in an hour unless another number is
  chosen. The count starts again with the app. After that a song that is played says how long to wait.
- Downloads leave a third of that number, at most 20, for songs that are played: with 30 they use 20. Then
  the list pauses, says when it goes on, and does so by itself while the app is open. It also goes on when a higher
  number is chosen.
- If YouTube says that there were too many requests, a long download stops, and the account isn't tried.
- Without a sign-in, a download stops at once if YouTube wants one for every song, and says so with a **Sign in**
  button. If it wants one only for some songs, those are named at the end.
- A slider in Settings changes that number, from 10 to 100, and says what it means for the account. yt-dlp's wiki
  puts YouTube's limits at about 300 songs an hour for guests and 2,000 for accounts, but advises to download
  little with an account. So 100 is a third of what stops a guest. Listening takes some 20 songs an hour.
- **Use my account for songs that need a sign-in** in Settings switches it off for songs. It is on at first.
- YouTube asks for a sign-in for songs with an age limit, for some private ones, and sometimes for every song,
  when it isn't sure that a person is asking ("confirm you're not a bot").
- When YouTube says that the sign-in has ended, the window's browser opens YouTube Music once, unseen, and hands
  over the renewed sign-in. It never does that by itself or at start. If Google asks for the person, TuneLink says
  that the sign-in has ended, and it is only tried again if you press Refresh.
- If that page doesn't load or takes too long, as over a slow VPN, the sign-in isn't counted as ended. The next
  question tries again.
- Settings, Account lists when the sign-in began, ended and was renewed, and why: the last 12 times. It is kept
  encrypted with the sign-in, holds nothing from the account, and goes when you sign out.
- Opening a page takes a few requests, because long lists arrive in parts.

## What each page gets

| | YouTube Music | YouTube |
|---|---|---|
| Your mixes | Mixes on the home page, such as My Supermix | Mixes on the home page, such as My Mix |
| Your playlists | The library's playlists, with Liked Music | Liked videos, Watch later and saved playlists |
| More | Other home rows, such as Listen again | |
| Read with | ytmusicapi | yt-dlp, `feed/playlists` and `feed/recommended` |

YouTube and YouTube Music share playlists, so the same one can appear under both. A mix is endless, so
TuneLink takes the first 50 songs. Songs you uploaded to YouTube Music yourself are listed, but may not
download: that isn't tested.

## How it is protected (PC)

- `account.bin` beside the library is encrypted with Windows DPAPI (`core/secrets.py`). It is not in
  `library.db`, so it never syncs. For Firefox, only the fact that Firefox is used is stored.
- The last pages are kept in `account-pages.bin`, encrypted the same way: your two pages and the last 30
  playlists and mixes you opened. They never sync. Signing out deletes them, and so does a new sign-in.
- The sign-in window is a separate program (`ui/signin_window.py`), so nothing in it can freeze or crash TuneLink.
  Its browser is WebView2 with its files in `account-browser` beside the library, for TuneLink alone. WebView2
  encrypts its cookies for this Windows user. Autofill is off. Signing out deletes the folder. It hands the cookies over
  through stdout, never through a file or a command line. It only opens Google's and YouTube's own addresses, and
  shows which one it is on. It closes without signing out, because that would end TuneLink's sign-in too.
- `media/account.py` refuses any request with the sign-in that isn't on a short list of reading ones.
- yt-dlp runs in `media/feed.py` for lists and in `media/signed_in.py` for songs. Both get the cookies through
  stdin, not a command line or a file. `media/fetch.py` has the rules for songs. The program for songs can be
  started ahead of time on the PC, but gets the cookies only when a song needs them, and ends after that song.
- The log says why a song failed. Should a cookie ever stand in that text, it is taken out first.
- Reading Firefox's sign-in makes a short-lived copy of its cookie file in the temporary folder (yt-dlp
  does this), which is deleted straight away.
- Errors from ytmusicapi can contain whole answers, so only their type and place are logged.

## For the phone

The phone runs the same Python (`media/account.py`, `saved_pages.py`, `feed.py`, `pages.py`, `service.py`)
in one helper process. It loads on Python 3.12 on Linux with only ytmusicapi, requests and yt-dlp, all pure Python.

    account = Account(store, pages=pages_store, feed=feed_in_process)

- `feed_in_process` runs yt-dlp inside the helper, so the cookies of a list never touch a file or a second process.
- A song that needs the sign-in is fetched by `media/signed_in.py`, a second process of the app itself, so that it
  can be stopped at once. It gets the cookies through stdin, as on the PC.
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
to `account.sign_in(...)`, which accepts bare cookies. The WebView's cookies stay in the app's own storage, where other apps can't read
them, and are never backed up. The cookies are taken a moment after YouTube Music has opened, and then the page is closed: an open
page renews the sign-in for itself, and YouTube ends a copy that is two renewals behind (measured by others: Music
Assistant, pull request 7448, where a copy that nobody renewed lasted 21 days). When a question is answered with "expired", a WebView opens YouTube Music once,
unseen (`SignInBrowser.kt`), `account.renew(...)` takes its cookies, and the question is asked again. After a
failure it waits 10 minutes, unless the person presses Refresh. Signing out clears the WebView. Google may refuse to sign in inside a WebView, so try this before
building on it. If it is refused, the phone works without an account.

**Not recommended: taking the sign-in from the PC.** The link is encrypted, so the transfer itself would be
safe. But a sign-in is worth as much as a password, and a second copy means that a lost phone opens the
account. Both devices would also use one sign-in, whose short-lived parts are renewed: people report that two
users of one sign-in can end it for each other. Whether Google ends it for being used on two devices is not
documented, and not tested here. So each device signs in for itself, and the link never carries it.

## Not proven yet

The parsing, storage and error handling are tested with made-up answers in YouTube's form, run through the real
ytmusicapi and yt-dlp, and the PC's sign-in window with the real WebView2 and a made-up site
(`pc/packaging/test_signin_window.py`). It has also been tried with a real account, past
Google's recovery page. Not tried: fetching a song with a real
account, reading a real Firefox, how YouTube answers an ended sign-in, how long a
sign-in lasts, also without the tie to one browser, opening a YouTube mix, and signing in inside the phone's WebView.

## Check on the PC

1. Settings, sign in with the button. Your account name should appear.
2. Open YouTube Music's page: are your mixes and playlists there? Open one of each, and play a song.
3. Do the same on YouTube's page.
4. Open the lists made for you: Liked Music and My Supermix under YouTube Music, and Liked videos, Watch later
   and My Mix under YouTube. Compare the first few songs with the same list in your browser. Mixes change, so
   they only have to be your kind of music, not the same songs. Also open one playlist you know is private.
5. Close TuneLink and start it again. You should still be signed in. Look again the next day: the
   sign-in may have ended by then.
6. Open the same pages again. They should appear at once, with the time they were read. Press Refresh, and
   that time should change.
7. Sign out. The pages should be gone, and search should still work.
