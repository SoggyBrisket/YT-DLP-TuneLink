# Design

How TuneLink looks and behaves, for the PC and the phone. The PC's values are in
`pc/src/tunelink/ui/theme.py`. `pc/tests/test_look.py` checks that this table matches them.

Two ideas shape it. **Listening is a player**: a bar that is always there, cover art, a queue, previous,
next, shuffle and repeat. **Finding is a website**: a search box, results with pictures in sections, pages
that open, and back and forward. The covers bring the colour, so everything around them stays calm.
Use our own icons, words and names, never another service's.

## Themes

| Name | Id | | Background | Panel | Surface | Raised | Line | Text | Muted | Accent | On accent |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Midnight | `midnight` | dark | `#12141C` | `#0B0D13` | `#1B1E29` | `#262A38` | `#2F3446` | `#F3F4F8` | `#A3A9BC` | `#8EA2FF` | `#0B0D13` |
| Daylight | `daylight` | light | `#FFFFFF` | `#F4F5F9` | `#F1F2F7` | `#E3E6F0` | `#D5D9E5` | `#15171F` | `#565C6E` | `#3D52D5` | `#FFFFFF` |
| Black | `black` | dark | `#000000` | `#000000` | `#131313` | `#222222` | `#2E2E2E` | `#FFFFFF` | `#A8A8A8` | `#EDEDED` | `#000000` |
| Ocean | `ocean` | dark | `#0B1B26` | `#07131C` | `#122838` | `#1A374B` | `#24475F` | `#EAF5FA` | `#9BB6C5` | `#4FD1D9` | `#06202A` |
| Plum | `plum` | dark | `#1D1226` | `#150C1D` | `#2A1B37` | `#382549` | `#48325C` | `#F7F0FB` | `#BBA6C9` | `#F58BC8` | `#2A0E20` |
| Ember | `ember` | dark | `#1E1512` | `#150E0C` | `#2C1F1A` | `#3B2A23` | `#4C3830` | `#FBF2EC` | `#C6AEA2` | `#FF9A62` | `#2B1206` |
| Meadow | `meadow` | light | `#FBFAF4` | `#F0EFE4` | `#F0EFE4` | `#E2E1D0` | `#D2D0BC` | `#1E2119` | `#565B4C` | `#2F6B4F` | `#FFFFFF` |

The default is `system`: Midnight or Daylight, following the device. On the PC it is called "Match Windows",
on the phone "Match phone". The choice belongs to one device and is never synced.

| Colour | Used for |
|---|---|
| Background | Behind the page |
| Panel | Sidebar, player bar, queue. On the phone: navigation bar and mini player |
| Surface | Cards, fields, menus, plain buttons, a row under the pointer |
| Raised | Selected or pressed |
| Line | Borders, and the part of a slider that isn't filled |
| Text, Muted | Titles; everything second to them |
| Accent, On accent | The one main button, what is playing, what is switched on; text and icons on it |

- Like and dislike have no colours of their own. A score above 0 is Accent, 0 is Muted, below 0 is Text.
  Always write the sign: +20, −10.
- Don't show a state by colour alone. A shuffle or repeat button that is on also has a dot below it.
- Muted text has a contrast of at least 4.5 to 1 on all four backgrounds, and Text at least 7 to 1.
- The top of a page about one thing takes a little of its cover's average colour, fading into Background:
  cap its HSL lightness at 0.36 (dark themes) or raise it to 0.64 (light), then mix 27% (dark) or 24%
  (light) of it into Background. That keeps Muted readable over any cover.
- No cover yet, or none at all: a diagonal gradient of two colours worked out from the id, with a white
  icon at 75%. The first is HSL hue `h`, the second `h + 38`, with `h` from the SHA-256 of the id.

## Type, spacing, shape

The system's own font: Segoe UI on Windows, the default (Roboto) on Android. Sizes are px on the PC, sp on
the phone.

| Style | PC | Phone | Weight |
|---|---|---|---|
| Display: greeting, name of an album | 34 | 28 | 700 |
| Heading: title of a page | 26 | 24 | 700 |
| Section | 19 | 18 | 650 |
| Strong | 15 | 16 | 600 |
| Body, song title | 14 | 16 | 400, titles 600 |
| Second line, artist | 13 | 14 | 400 |
| Small: times, column names | 12 | 12 | 400 |

- Page margin 32 on the PC, 16 on the phone, 24 unfolded. Gap between cards 16, between sections 20 to 24.
- Corners: covers in lists 5, covers on cards 8, large cover 14, panels 12, fields 8, buttons fully round.
- Song rows are 56 high with a 40 cover; on the phone 64 high with a 48 cover.
- Everything that can be pressed is at least 34 on the PC and 48 dp on the phone.
- Text that is too long ends in …, on one line. Titles come from other people: show them as plain text.

## Pages

| Page | What is on it |
|---|---|
| Home | Greeting, Recently played, Songs you like most, Your playlists. Empty: one button to Search |
| Search | Before: recent searches. After: chips All, YouTube Music, YouTube, then Songs (6, with Show all), Artists, Albums, Playlists, Videos |
| Album, artist, playlist, mix | Cover, name, facts, Play, Smart shuffle, Save as playlist, songs; an artist also has albums and similar artists. Artists, albums, EPs and singles have Download all songs |
| Download all songs | Number of songs, length and size, Download, Cancel, then every song with a ✕. For an artist: all albums, singles and EPs |
| Library | Play, Smart shuffle, Import music, find, sort by title, artist, album or score, all songs |
| A playlist of ours | The same, with rename, delete, moving songs, in its own order, and the switch **Exclude from library shuffle** |
| YouTube Music, YouTube | Two separate pages from the account: Your mixes, Your playlists, then what YouTube Music suggests. Refresh, with "Updated today at 14:05", "yesterday at" or "27 December" |
| Podcasts (PC) | Channels, with Look now and Add channel, then To watch, Watched and Older episodes, all newest first. With one channel chosen, a card says which of its videos are episodes, with Change: a podcast, a playlist, words in the title, or all. If TuneLink had to guess, a notice asks once. An episode has its picture with a line for the position, title, channel, length and day, its state, and one button: Play, Resume, Stop, Download, Try again, Sign in or Use my account |
| An episode (PC) | The video with its controls, then title, Mark as watched and Keep for ever. The player bar is hidden here |
| Devices | Pairing, each device with its state and buttons, the Wi-Fi switch |
| Settings | Tabs under the title, each with a few cards: Playback (songs, even volume, sleep timer, lyrics), Podcasts (PC: looking without the window, short videos, quality, days, room), Account, Devices (copy saved songs from the phone, on at first), Storage (songs, pictures, save and restore a backup), Appearance (themes), About (app updates, licences). It opens at the tab that was open last. What asks for a sign-in leads to Account |
| Now playing | Large cover, title, artist, Save for a song that isn't saved, where it plays from, what is up next or the lyrics. On the PC a plugin can show a video in place of the cover: as wide as there is room, in its own shape, with a button for full screen under it. The cover is there until the video runs, and without one it just stays, with no message |

**Account pages.** The sign-in is used only when it is needed. Show the saved copy at once, and ask YouTube
again only when the page is opened with a copy over a day old, or on Refresh, which the account's own playlists
and mixes also have. Never at start, on a timer, or when the window comes back. If asking fails or the sign-in
has ended, the saved copy stays and the message goes above it.

**Sleep timer.** 15, 30, 45, 60 or 90 minutes, or the end of what plays. It pauses that device once, says so, and is
off again. It isn't kept over a restart.

**PC.** Sidebar (232 wide): Home, Search, Library, Podcasts with the number of episodes to watch; *From your account* YouTube Music, YouTube; *This app*
Devices, Settings; *Plugins* those that are installed, each with a switch, then Get plugins with the number of
updates; *Playlists*. A plugin's switch works without opening its page. That page has the same switch, the
plugin's own controls and what there is to know about it. The Plugins page is only for finding, installing,
updating and removing. The plugin pages and Settings use at most 880 of the width. There, texts and switches
wrap, long buttons and choices end in …, and below 640 a plugin's buttons go under its text.
On top: back, forward and the search box, on every page. At the bottom the
player bar (88 high). The queue opens on the right (320 wide), or over the page when the window is narrower
than 1080. The smallest window is 780 by 560.

**Phone, folded** (window narrower than 600 dp). A navigation bar with four entries: **Home, Search,
Library, Devices**. Library has chips: Songs, Playlists, YouTube Music, YouTube. Settings is the gear at
the top of Home. Above the navigation bar sits the mini player (64 dp): cover, title, artist, play and
next, with a thin line for the position. Pressing it, or swiping up, opens Now playing over the whole
screen: cover, title, dislike, score and like, position, then shuffle, previous, play, next, repeat, and
the queue as a sheet from below. Cards are two across, in rows that scroll sideways. The system's Back
does what Back does on the PC.

**Phone, unfolded** (600 dp and wider; the Pixel 10 fold's inner screen is almost square). A navigation
rail on the left replaces the bar, and now has room for YouTube Music, YouTube and Settings. The page gets
up to 5 cards across. From 840 dp, or whenever Now playing is open, use two panes: the page or the cover on
the left, the queue on the right. The mini player becomes the PC's player bar without the volume.

- Decide by the width of the window, never by the model of the phone: split screen makes it narrow too.
- Folding and unfolding must keep the page, the scroll position, typed text and the music.
- Half folded on a table (`FoldingFeature.State.HALF_OPENED`, horizontal fold): cover above the fold,
  controls below it. Never put a button on the fold.

**Watch** (`docs/watch.md`). Round, 228 dp wide and scaled to other sizes, with three pages side by side and dots below:
the player, the lyrics, and more. The player has title and artist, previous, play and next, then dislike, score and like;
Save takes the place of dislike and score for a song that isn't saved. The ring around the edge is the position. The
**crown is the volume on every page**, and shows it large for a moment. More has smart shuffle, repeat, up next (pressing it
skips to it) and the app's version. Swiping right on the player closes the app, as everywhere on the watch. The screen
stays on only while lyrics are followed. The song's cover lies behind all three, with as much black over it as its
lightest part needs: at most 38% lightness under the title and buttons, 22% under the score, and 17% on the other two pages. It uses the phone's theme, but Midnight for the light ones. The font size counts up to 1.15.

## How things behave

- **Playing a song** in a list plays it, then the rest of that list. It ends smart shuffle. Songs that
  aren't here come from YouTube when the queue reaches them. The next one, and only that, is got ready as soon as the song before it
  is all here. After a song from a search that also has to play for 20 seconds, or half of it if it is short,
  because people try out several there. Smart shuffle draws its next song at that moment too. With *Play songs
  from YouTube when the queue reaches them* off, they are skipped.
- **No silence before a song.** What plays goes on, with its queue, until the picked song can start. A line above
  the player says what comes and when, with **Cancel**. The same goes for Next, also from headphones, the
  notification and the watch. While waiting:
  - Another pick takes the place of the first. Next counts from the song that is waited for. Previous cancels.
  - A pause also counts for the song that comes: it arrives paused.
  - If the song that plays ends first, the player goes to the one that is waited for, as if nothing had played.
  - If the picked song fails, a message says why and nothing else changes. If it came through Next, the one after
    it is tried, 3 at most.
- **A saved song fills in** if nothing plays and the wait is longer than 2 seconds. It is drawn like in smart
  shuffle, the line says why it plays, and it doesn't count as played. Pausing it doesn't pause the song that
  comes, but pulled out headphones do. Cancel leaves only the saved song. Settings has a switch, on at first.
- **Playing isn't downloading.** A song starts as soon as its first part is here, and the rest keeps coming.
  YouTube holds a song back until the ads before it could have been watched. The line above the player counts that down.
  Going to a place that hasn't arrived waits for it. The last 15 songs, or as many as the person chose (5 to 100, on each device), stay on the device for a while, so
  playing or saving one again doesn't ask YouTube twice; the oldest goes first, and never one that plays, comes
  next or is being saved. They aren't in the library, don't sync, and paired devices don't see them. Home shows
  them under Recently played. Settings says how much room they take and can clear them.
- **Save** stands in the player while such a song plays. It puts the song into the library with the copy that is
  here, and then the cover, details and lyrics as for any download. Liking it, or adding it to the library or a
  playlist, saves it too. The first time, a message explains this, once.
- **Skipping** fast fetches only the song where it stops: after another one it waits 0.8 seconds. A song that
  nobody waits for any more is stopped. One is fetched for playing at a time.
- **When the connection breaks** while a song arrives, what is here plays to its end. Then the song stays, and
  Play goes on at the same place.
- **A song that can't be got**: if the queue came to it, say so and go on; after 3 in a row, stop and say
  that. If the person chose the song, stay on it, so that Play tries again.
- **Download all songs** never starts before the person has seen the list. The same song on several albums is
  listed once (same title apart from "feat." and "Remastered", same artist, within 3 seconds in length), and
  not at all if any copy is here. While an artist's albums are read it says how many, and Cancel stops it. An
  album that can't be read is named, and the rest is shown. It never uses the sign-in.
- **Every download** waits in one queue, on the PC and the phone: one song at a time with 5 to 8 seconds between
  them, because YouTube refuses guests after some 300 songs in an hour (yt-dlp's wiki). Up to 3 songs picked
  together go before a long list and join the library at once; the others join it when their turn comes. A song that is
  played doesn't wait for the queue, and one that was just played is saved from its copy without asking YouTube. One
  that fails doesn't stop the rest; 5 in a row, or YouTube refusing, does. Each song may use the account
  if YouTube asks for a sign-in (`docs/account.md`), and the list says so first. When the account was
  used enough for this hour, the queue pauses: "20 of 84 songs downloaded. It goes on by itself at 18:40, so
  that your account isn't used too much." When YouTube refuses, the player stops too, instead of asking for the next song.
  If a sign-in would help, there is one message with a **Sign in** button.
  "Downloading song 12 of 84" with Stop stands on the library, playlists, albums and artists, and afterwards how it
  went, until OK; nothing stays after a few picked songs that went well. After the app was closed, Download all
  songs goes on with what is missing. A public playlist has **Download all** on its page, which starts right away.
- **Import music** offers files or a folder. A folder is searched with everything in it, and before anything is copied it says how
  many files there are, how much room they take and that the originals stay as they are. "Importing file 12 of 340" with Stop
  stands on the library, songs appear while it goes on, and afterwards it says how many were imported, were there already or
  couldn't be, with their names and why, until OK.
- **Public playlists**: the link of one can be pasted into the search. Beside the account's risk, Settings
  recommends them, with a button that opens Search. The slider for songs an hour with the account has its
  meaning below it, and scrolling the page over it must not move it.
- **The queue**: songs added by hand go first, then the list goes on where it was.
- **Previous** starts the song again after 3 seconds of playing, before that it goes to the song before.
- **Repeat** goes from off to the queue to one song. Pressing Next leaves a repeated song.
- **Smart shuffle** follows `docs/data-model.md`. On a page it starts at once, and pressing it again draws
  another song. In the player bar it applies from the next song on. On pages from YouTube, songs that aren't
  downloaded can be drawn too, because nothing there is.
- **An excluded playlist** keeps its songs out of what TuneLink picks from the whole library: smart shuffle there,
  the saved song that fills a silence, and Play on the watch with nothing chosen. They still play when picked, in
  the library's own order, and from any playlist they are in. The switch syncs; 0.7.0 and older keep it but
  don't follow it.
- **Like** on a song that isn't in the library adds it first. **Dislike** needs a song in the library.
- **Episodes** go on where they were left, and count as watched at 90%, because many end with advertising. The
  message then says until when the episode stays, and has Undo. Playing one pauses the music, or stops waiting for a song, and leaving its page stops it.
  In full screen the controls and the pointer go away about 2 seconds after the mouse last moved.
- **Closing the window** with channels leaves TuneLink beside the clock. The first time, Windows shows a message
  that says so and how to end it.
- **Removing** never asks. It says what it did, with Undo for 12 seconds.
- **Loading**: show the page at once, and each part when it arrives. What has arrived doesn't move or lose
  its selection. A part that fails says so and leaves the others.
- **Empty and failed pages** say why in a sentence, and offer the one thing that helps.
- **Pictures** come only over https from ytimg.com, ggpht.com and googleusercontent.com, on the phone also from music.youtube.com/image/ (radios), because a paired
  device can send any address. Never wait for them. A cover saved on the device is used first. On the phone, songs show a small one until they are played or
  downloaded; then the large one is fetched and kept, for a song that was only played as long as its copy. One that
  can't be loaded is asked for again after 2, 10, 30 and then every 60 seconds while it is in sight; meanwhile a
  song shows the still of its video, from i.ytimg.com or else img.youtube.com, or a coloured stand-in. An address that doesn't answer is given
  up after seconds, IPv4 ones come first, and Settings, Storage lists why pictures didn't load. The others take
  1 GB on disk, or what the person chose in Settings, up to no limit; the oldest go first. The PC keeps 64 MB in memory.
- **Lyrics** open with the lyrics button of the player. On the PC they share the place of the queue in Now
  playing; on the phone they take the place of the cover. With times, the line being sung is in Text,
  larger and bold, and the others in Muted. It glides to the middle and stays there, and pressing a line plays from there. After
  scrolling by hand, wait 5 seconds and then catch up, without waiting for the next line. A line without words shows ♪. Below them stands who wrote them down.
  Translate, above the lyrics, is there unless they are surely in the person's language, and stays as it was left.
  Each line then has its translation under it, smaller, in Accent while it is sung; "Translating…" and problems
  stand above the lines. The language is the system's, or another from Settings.
  Without lyrics it says "No lyrics for this song.", in Muted: that is normal, not a problem.
- **Messages** appear above the player for 5 seconds.

## For everyone

Each button has a name for screen readers, and its tooltip on the PC says the same. Everything works with
the keyboard; what has the focus has an Accent ring or bar. Follow the phone's font size and its setting
for less motion.

PC keys: the keyboard's own keys for playing, through Windows and so also behind other apps, once TuneLink has
played · Ctrl+F search · Alt+Left and Alt+Right back and forward · Ctrl+P play or pause · Ctrl+Left and
Ctrl+Right previous and next · in an episode Space or K play or pause,
Left and Right or J and L jump, F full screen, M sound, Esc back · in a list Enter plays, Del removes, Alt+Up and Alt+Down move.
