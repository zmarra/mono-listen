# Mono-Listen feature wishlist

Add ideas anywhere below. Mark finished items with [x].

## App

- [ ] Setting to manage how long downloads stay on the phone (for example: delete right after playing, after 1 day, after 1 week, or keep until I delete).
- [ ] Ask a question about an episode: chat with Claude over the episode's transcript ("what did he say about X?", "summarize the second half"). The Mac already keeps every transcript, so this mostly needs a chat screen and one API call.
- [ ] Playback speed options like Apple Podcasts: a default speed, a per-show speed that overrides it, and finer steps. Possibly also voice boost and trimming silence.

## Server

- [ ] Move the server to the spare Windows PC laptop, running 24/7, so the MacBook can sleep or be away. Notes:
  - Need the PC's specs first (CPU, GPU, RAM). Whisper is fast on the Mac's M1 Max; on a PC it's fast only with an NVIDIA GPU, otherwise slow but workable, or use a paid transcription API.
  - The nightly app reinstall still needs a Mac with Xcode (free Apple ID), so the MacBook would still have to reach the phone once a week. The $99 account with TestFlight would remove that.
  - The hotspot guard and Tailscale both work on Windows, but the hotspot check needs a Windows version.

## Sharing with other people

- [ ] Let other people use Mono-Listen without plugging their phones into my laptop. Needs the $99 Apple Developer account (TestFlight install links), a login per person on the server, and a way for them to reach my Mac (Tailscale sharing).

## Done

- [x] Cut ads from subscribed podcasts automatically
- [x] YouTube videos and channels, with SponsorBlock
- [x] Rumble videos and channels
- [x] Add one-off episodes and videos by link or the Share button
- [x] Delete after a full listen or 30 days, with a Keep option
- [x] Pause all downloading and processing when the Mac is on a phone hotspot
- [x] Phone downloads episodes on Wi-Fi only
- [x] Special instructions for the ad cutter (for every show, and per show), plus Re-cut
- [x] "Cut ads" switch per show and per added link (off = original audio)
- [x] Bigger Add button; keyboard hides on Add, Return, scrolling or tapping outside
