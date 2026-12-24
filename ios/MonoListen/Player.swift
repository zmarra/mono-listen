import AVFoundation
import MediaPlayer
import UIKit

/// Plays downloaded episodes: resume position, speed, lock-screen controls.
@MainActor
final class Player: ObservableObject {
    static let shared = Player()

    @Published var current: Episode?
    @Published var isPlaying = false
    @Published var position: Double = 0
    @Published var duration: Double = 0
    @Published var rate: Float = UserDefaults.standard.object(forKey: "rate") as? Float ?? 1.0

    private let player = AVPlayer()
    private var timeObserver: Any?
    private var endObserver: NSObjectProtocol?
    private var markedPlayed = false

    /// Counts as a full listen once you're this close to the end (skipping outros is fine).
    private let finishedFraction = 0.95

    init() {
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio)
        setupRemoteCommands()
        timeObserver = player.addPeriodicTimeObserver(
            forInterval: CMTime(seconds: 1, preferredTimescale: 1), queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.tick() }
        }
        restoreLast()
    }

    /// `restoring`: putting back the last episode at launch, which leaves the queue as you arranged it.
    func play(_ ep: Episode, restoring: Bool = false) {
        let file = Store.file(for: ep.id)
        guard FileManager.default.fileExists(atPath: file.path) else { return }
        if current?.id == ep.id {
            resume()
            return
        }
        finishCurrentIfPlayed()
        current = ep
        markedPlayed = false
        if !restoring { Store.shared.moveToTop(ep.id) }   // what's playing heads the queue; the rest follow in order
        UserDefaults.standard.set(ep.id, forKey: "lastEpisode")
        let item = AVPlayerItem(url: file)
        player.replaceCurrentItem(with: item)
        rate = rate(for: ep)
        duration = ep.duration ?? 0
        let saved = UserDefaults.standard.double(forKey: "pos-\(ep.id)")
        if saved > 0 { player.seek(to: CMTime(seconds: saved, preferredTimescale: 1)) }
        position = saved
        if let o = endObserver { NotificationCenter.default.removeObserver(o) }
        endObserver = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemDidPlayToEndTime, object: item, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.ended() }
        }
        resume()
    }

    func resume() {
        try? AVAudioSession.sharedInstance().setActive(true)
        player.playImmediately(atRate: rate)
        isPlaying = true
        updateNowPlaying()
    }

    func pause() {
        player.pause()
        isPlaying = false
        save()
        updateNowPlaying()
    }

    func toggle() { isPlaying ? pause() : resume() }

    /// Stop and forget the current episode (signing out).
    func stop() {
        pause()
        player.replaceCurrentItem(with: nil)
        current = nil
        UserDefaults.standard.removeObject(forKey: "lastEpisode")
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
    }

    func skip(_ seconds: Double) { seek(to: position + seconds) }

    func seek(to t: Double) {
        let target = max(0, min(t, max(duration - 1, 0)))
        player.seek(to: CMTime(seconds: target, preferredTimescale: 600))
        position = target
        updateNowPlaying()
    }

    // MARK: speed
    // A default speed for everything, plus an optional speed saved per show.

    var defaultRate: Float { UserDefaults.standard.object(forKey: "rate") as? Float ?? 1.0 }

    func showRate(_ showID: Int) -> Float? {
        UserDefaults.standard.object(forKey: "speed-show-\(showID)") as? Float
    }

    /// Speed for an episode: its show's saved speed, or the default.
    func rate(for ep: Episode) -> Float {
        if let id = Store.shared.show(of: ep)?.id, let r = showRate(id) { return r }
        return defaultRate
    }

    /// Change speed live. forShow saves it for the current show; otherwise it becomes the default.
    func setRate(_ r: Float, forShow: Bool) {
        let r = (r * 20).rounded() / 20   // keep it to clean 0.05 steps
        rate = r
        if forShow, let ep = current, let id = Store.shared.show(of: ep)?.id {
            UserDefaults.standard.set(r, forKey: "speed-show-\(id)")
        } else {
            UserDefaults.standard.set(r, forKey: "rate")
        }
        if isPlaying { player.rate = r }
        updateNowPlaying()
    }

    func clearShowRate() {
        guard let ep = current, let id = Store.shared.show(of: ep)?.id else { return }
        UserDefaults.standard.removeObject(forKey: "speed-show-\(id)")
        rate = defaultRate
        if isPlaying { player.rate = rate }
        updateNowPlaying()
    }

    private func tick() {
        // Ask the player for the time: one queued before switching episodes still carries the
        // last episode's position, which could mark the new one played as soon as it starts.
        let t = player.currentTime().seconds
        guard current != nil, t.isFinite else { return }
        position = t
        if let d = player.currentItem?.duration.seconds, d.isFinite, d > 0 { duration = d }
        if Int(t) % 5 == 0 { save() }
        if !markedPlayed, duration > 0, t / duration >= finishedFraction, let ep = current {
            markedPlayed = true
            Task { await Store.shared.send(ep.id, "played") }
        }
    }

    /// Started but not finished: there's a saved place in it and it isn't marked played.
    func isPartHeard(_ ep: Episode) -> Bool {
        !ep.played && UserDefaults.standard.double(forKey: "pos-\(ep.id)") > 0
    }

    private func save() {
        guard let ep = current else { return }
        UserDefaults.standard.set(position, forKey: "pos-\(ep.id)")
    }

    private func ended() {
        isPlaying = false
        guard let ep = current else { return }
        markedPlayed = true
        Task { await Store.shared.markPlayed(ep) }
        // Roll on to the next downloaded episode in the Up Next queue.
        if let next = Store.shared.next(after: ep.id) {
            play(next)
        } else {
            finishCurrentIfPlayed()
            current = nil
        }
    }

    /// When leaving an episode you finished, forget its position. The file itself is
    /// deleted when the Mac drops the episode, following the show's "Keep downloads" setting.
    private func finishCurrentIfPlayed() {
        guard let ep = current, markedPlayed else { return }
        UserDefaults.standard.removeObject(forKey: "pos-\(ep.id)")
        Task { await Store.shared.refresh() }
    }

    private func restoreLast() {
        // Shows the last episode in the mini player after a relaunch (paused).
        let id = UserDefaults.standard.integer(forKey: "lastEpisode")
        guard id != 0, FileManager.default.fileExists(atPath: Store.file(for: id).path) else { return }
        Task {
            await Store.shared.refresh()
            if let ep = Store.shared.allEpisodes.map(\.episode).first(where: { $0.id == id }), current == nil {
                play(ep, restoring: true)
                pause()
            }
        }
    }

    // MARK: lock screen

    /// Skip lengths in seconds (Settings). Used by the player buttons, lock screen and car.
    static var skipForward: Double {
        let v = UserDefaults.standard.double(forKey: "skipForward"); return v > 0 ? v : 30
    }
    static var skipBack: Double {
        let v = UserDefaults.standard.double(forKey: "skipBack"); return v > 0 ? v : 15
    }

    func refreshSkipIntervals() {
        let c = MPRemoteCommandCenter.shared()
        c.skipForwardCommand.preferredIntervals = [NSNumber(value: Player.skipForward)]
        c.skipBackwardCommand.preferredIntervals = [NSNumber(value: Player.skipBack)]
    }

    private func setupRemoteCommands() {
        let c = MPRemoteCommandCenter.shared()
        c.playCommand.addTarget { [weak self] _ in self?.resume(); return .success }
        c.pauseCommand.addTarget { [weak self] _ in self?.pause(); return .success }
        c.togglePlayPauseCommand.addTarget { [weak self] _ in self?.toggle(); return .success }
        c.skipForwardCommand.preferredIntervals = [NSNumber(value: Player.skipForward)]
        c.skipForwardCommand.addTarget { [weak self] _ in self?.skip(Player.skipForward); return .success }
        c.skipBackwardCommand.preferredIntervals = [NSNumber(value: Player.skipBack)]
        c.skipBackwardCommand.addTarget { [weak self] _ in self?.skip(-Player.skipBack); return .success }
        // Car steering wheels, headphone double/triple-taps and many Bluetooth remotes send
        // "next/previous track" instead of "skip". In a podcast player those mean skip too.
        c.nextTrackCommand.isEnabled = true
        c.nextTrackCommand.addTarget { [weak self] _ in self?.skip(Player.skipForward); return .success }
        c.previousTrackCommand.isEnabled = true
        c.previousTrackCommand.addTarget { [weak self] _ in self?.skip(-Player.skipBack); return .success }
        // Some cars send seek (hold) commands; treat a hold the same as a skip.
        c.seekForwardCommand.addTarget { [weak self] e in
            if let e = e as? MPSeekCommandEvent, e.type == .beginSeeking { self?.skip(Player.skipForward) }
            return .success
        }
        c.seekBackwardCommand.addTarget { [weak self] e in
            if let e = e as? MPSeekCommandEvent, e.type == .beginSeeking { self?.skip(-Player.skipBack) }
            return .success
        }
        c.changePlaybackPositionCommand.addTarget { [weak self] e in
            if let e = e as? MPChangePlaybackPositionCommandEvent { self?.seek(to: e.positionTime) }
            return .success
        }
    }

    private func updateNowPlaying() {
        guard let ep = current else {
            MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
            return
        }
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: ep.title,
            MPMediaItemPropertyArtist: Store.shared.show(of: ep)?.title ?? "MonoListen",
            MPMediaItemPropertyPlaybackDuration: duration,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: position,
            MPNowPlayingInfoPropertyPlaybackRate: isPlaying ? Double(rate) : 0,
        ]
        if let art = ArtworkCache.image(for: ep.imageURL) {
            info[MPMediaItemPropertyArtwork] = MPMediaItemArtwork(boundsSize: art.size) { _ in art }
        }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
    }
}

/// Small in-memory cache so the lock screen can show artwork.
enum ArtworkCache {
    private static var cache: [URL: UIImage] = [:]

    static func image(for url: URL?) -> UIImage? {
        guard let url else { return nil }
        if let img = cache[url] { return img }
        Task.detached {
            if let (data, _) = try? await URLSession.shared.data(from: url), let img = UIImage(data: data) {
                await MainActor.run { cache[url] = img }
            }
        }
        return nil
    }
}
