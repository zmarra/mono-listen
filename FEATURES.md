# MonoListen feature wishlist

Versioning: 0.x while it's a pre-alpha for me only; 1.0 when friends get it through TestFlight. Bump the minor version (0.2, 0.3, ...) for each batch of features, the patch version for fixes.

Add ideas anywhere below. Mark finished items with [x].

## App

- [ ] **TOP PRIORITY: app says "Can't reach your Mac" even though the server is on the PC.** The app does talk to the PC; the error text is old, and the real problem is that loading the library is too slow (about 2 MB and 30+ seconds now that shows have thousands of back-catalog episodes, worse over a relayed Tailscale connection), so the app gives up. Fix: compress the response, send only recent back-catalog episodes (load older ones on demand), longer timeout, and neutral error text ("Can't reach the MonoListen server").
- [ ] **HIGH PRIORITY: work fully offline.** With no internet or no route to the server, the app shows "Loading..." and no episodes, even though episodes are downloaded. Fix: save the last library on the phone and show it instantly at launch, play anything downloaded with no connection, queue played/keep/cut actions and send them when the server is back, and show a small "Offline, showing downloaded episodes" note instead of a spinner.
- [ ] **HIGH PRIORITY: Mac app, for my own use only (no distribution).** A MacBook version of MonoListen to browse, listen and manage shows, now that the PC is the server (the Mac becomes just another player, like the iPhone). Same features as the iPhone app, including offline listening.

- [ ] Load Now Playing first: at launch, the Now Playing bar and screen (current episode, artwork, position) are one of the last things to appear, after the library and lists. Flip the order: restore what was playing from the phone right away so you can tap play instantly, then fill in the library, Up Next and show pages behind it.

- [ ] Open a show's page from Up Next: tap the show name (or a button) on an episode in the Up Next tab to go to that show's page, the same page you reach from the Shows tab. (0.3.0: long-press an episode, Go to Show. Not tested on the phone yet.)

- [ ] Up Next as a queue (0.3.0, not tested on the phone yet): drag to reorder (Edit), swipe or long-press for Play Next / Play Last, long-press for Move to Top / Move to Bottom, sort Newest or Oldest First, playing an episode moves it to the top and the queue plays on in order. New episodes go to the top or bottom (Settings > Playback). The order is kept on each device.

- [ ] Downloads tab (0.3.0, not tested on the phone yet): what's downloading to the phone (with "Waiting for Wi-Fi" instead of a stuck bar), what the server is cutting or waiting on, and storage used. Tabs are now Up Next, Shows, Downloads, Settings; adding an episode link moved to the + menu on Shows.

- [ ] Audio quality setting: smaller files (lower bitrate) to save phone storage. Maybe later.

- [ ] Volume boost / voice clarity for quiet guests.


- [ ] Performance pass: make the app faster and smoother (lighter episode lists for big back catalogs, quicker launch, caching artwork) and speed up cutting where possible.

- [ ] Owner controls, separate from the user app: take "Keep audio on the Mac" and the monthly Claude budget out of the app's Settings (users see the budget read-only at most), but keep them adjustable for me. Options, simplest first:
  - an admin section on the Mac's existing status web page (works from any browser over Tailscale), or
  - admin-only settings in the same app, shown only to my account once user accounts exist, or
  - a small separate admin app, if the first two aren't enough.

- [ ] Smart Up Next order: rank by what you actually listen to, not just release date. Simple version: give each show a score from your recent listening (e.g. share of its last few episodes you finished, recent plays count more), then sort Up Next by show score with newer episodes breaking ties, so a new episode of a show you always finish beats a newer one from a show you skip. Keep a "Newest first" option.

- [ ] Share button for whatever is playing (podcast episode, YouTube video, Rumble video, etc.), plus on episodes and shows in lists. It shares a link to the original source, never to MonoListen: the episode's own page (Apple Podcasts, Spotify or the show's website), the YouTube or Rumble video link, or the show's page when there's no episode link. Uses the standard iPhone share sheet, so it works with Messages, email, etc., and anyone can open it without MonoListen. Later, for MonoListen users, a link that opens the ad-free episode in their app.

- [ ] Tip button next to the Claude spend in Settings, linking to my Venmo (@zmarra, venmo.com/u/zmarra). Label ideas: "Chip in for the AI costs", "Support MonoListen", "Buy me a coffee". (Fine for TestFlight friends; Apple's rules on outside payment links would matter only for an App Store release.)

- [ ] Episode info (i) button on the Now Playing screen too, not just in the episode lists: opens the same details sheet (description, date, length, ads cut).

- [ ] Professional, neutral wording throughout the app: no examples or text that point to particular shows or the owner's listening habits. (In-app examples already changed to "Brand X".)

- [ ] Remove special instructions entirely (per show and on the Add screen): the app's only job is removing ads, so users don't give the ad cutter requests. Keep the per-show "Cut ads" on/off switch; problems with cuts go through Report a problem instead.

- [ ] Sharper ad boundaries: cuts sometimes start a few seconds into the ad. Add a second, focused pass on the ~20 seconds around each cut (word-level timestamps, plus silence/music-change detection) to trim exactly where the ad starts and ends without losing show content. Cost: a second small Claude call per ad break, roughly doubling the ~0.3 cents per episode, so still well under a cent.
- [ ] Smoother, clearer cuts: a short spoken or soft tone marker at each cut (e.g. "48 seconds of ads skipped"), or a gentler crossfade, so jumps don't sound abrupt. Could be an option per show.

- [ ] One home for all spoken audio (not music): audiobooks you own as DRM-free files (MP3/M4B, e.g. from Libro.fm) with chapters and long-term resume, plus other spoken formats like lectures, talks and saved articles read aloud. Same library, player and per-show settings. (DRM-protected stores like Audible are out of scope.)

## Server


## Project

- [ ] Put MonoListen on GitHub as a proper project: a private repo (it handles other people's audio and holds a server token, so private is safer), with a README, issues for the roadmap items, and the secrets (.env, ios/Shared/Config.swift) kept out as they already are. The local git history (all work so far) would go up as-is.

## Sharing with other people

- [ ] Make it usable by others. Goal: go through the full app development process, even if it never reaches the App Store (Apple would likely reject an ad-cutting app). Steps:
  - Get the $99 Apple Developer account and hand out the app through TestFlight as internal testers only: add a handful of friends and family to the App Store Connect team (up to 100 allowed), which needs no Apple review. No external TestFlight, no App Store. Installs are by invite, no cable, and builds last 90 days.
  - Move off Tailscale to a public, secured server address (on the Mac or a cheap cloud server), with HTTPS.
  - Simple per-user accounts, so each person sees only their own shows, settings and budget. Login is a single key, no password: the person's name plus six random characters (e.g. Name-k7q4m2), easy to type but practically impossible to guess, plus a limit of a few failed logins per minute.
  - Admin page for me: list users, create and revoke login keys, set each user's monthly Claude spend cap, and see their spend.
  - Default limit of 2 auto-downloaded shows per user to keep costs down (one-off episodes still allowed), which I can raise per person, e.g. for friends who chip in via Venmo.
  - Modest cost and load planning for a handful of users: Claude cost is about $0.003 per episode with Haiku, so a per-user monthly cap of a few dollars is plenty; the Mac (or PC) can handle a few people's shows.
  - Gather feedback from testers: TestFlight's built-in screenshot feedback, the in-app "Report a problem" button, and a short check-in with each tester. Collect it in one place and feed it back into this list.
- [ ] Listener privacy: the server operator (me) shouldn't be able to see who listens to what. True end-to-end encryption isn't possible here, because the server has to hear the audio to transcribe it and cut the ads. So the goal is that the server knows which episodes it processed, but not which person asked for or listened to them:
  - No per-user listening logs: plays, progress, finishes and skips stay on the user's device. The server logs no user identity next to episode activity.
  - Shared episode cache keyed by episode, not by user: an episode is downloaded and cut once, and anyone who wants it gets the same file, so the cache itself doesn't reveal who requested it.
  - Subscriptions and listening history stored encrypted with a key that only the user's device holds; the server keeps just an encrypted blob it can't read (for backup and syncing between the user's own devices).
  - Prompt deletion of processed audio and transcripts once they've been delivered, instead of keeping them around.
  - Self-host option for anyone who wants full privacy: run their own server, so nobody else sees anything.
  - Say plainly in the app what the server can and can't see.

## Someday

Ideas for much later, not on the active roadmap.

- [ ] Ask a question about an episode: chat over its transcript ("what did they say about X?", "summarize the second half"). The server already keeps every transcript.

## Done

- [x] Cut ads from subscribed podcasts automatically
- [x] YouTube videos and channels, with SponsorBlock
- [x] Rumble videos and channels
- [x] Add one-off episodes and videos by link or the Share button
- [x] Delete after a full listen or 30 days, with a Keep option
- [x] Pause all downloading and processing when the Mac is on a phone hotspot
- [x] Phone downloads episodes on Wi-Fi only
- [ ] Mac app (Designed for iPhone) also waits for Wi-Fi on a phone hotspot, with a backup hotspot check
- [x] Special instructions for the ad cutter, per show and per added link, plus Re-cut
- [x] "Cut ads" switch per show and per added link (off = original audio)
- [x] Bigger Add button; keyboard hides on Add, Return, scrolling or tapping outside
- [x] Keep downloads setting per show (until finished, 1 day, 1 week or 30 days after finishing, or until deleted), plus Keep per episode
- [x] Episode file sizes and total space used on the phone
- [x] Per show: how long to keep finished episodes and when to remove unplayed ones
- [x] History of removed episodes with Download again (re-cuts for free if the Mac already deleted the audio)
- [x] Mac storage cleanup (keeps audio 1 day to 30 days after the phone is done with it)
- [x] Monthly Claude budget (default $2) with spend tracking; episodes wait or download with ads when it runs out
- [x] Dark mode follows the iPhone setting
- [x] Show pages list every episode in three sections: on this iPhone, cut on the Mac, not cut yet (Download or Cut & download)
- [x] Auto-download new episodes on/off per show
- [x] Cancel cuts on the Mac and downloads to the phone
- [x] Episode order per show (newest or oldest first)
- [x] Release date and description on every episode, plus an episode details screen
- [x] Speed per show (or for all shows) with 0.05x steps, presets, and a smooth speed sheet
- [x] Special instructions are ads-only (no cutting of non-ad content)
- [x] Report a problem (from the player, an episode's details, or Settings); reports listed on the Mac's status page
- [x] Send feedback from Settings; feedback and problem reports also land in a Google Sheet
- [x] Notification when a new cut episode finishes downloading
- [x] Car steering-wheel / headphone next and previous buttons skip forward and back; skip lengths are a setting
- [x] Server moved to the Windows PC laptop (RTX 4060 GPU Whisper), running 24/7; the Mac only does the nightly app reinstall
