import Foundation
import Network
import UIKit
import UserNotifications

/// The library from the server, plus which episodes are downloaded on this phone.
/// The last library is saved on the phone, so the app opens instantly and works offline;
/// played/keep changes made offline are queued and sent once the server is reachable.
@MainActor
final class Store: ObservableObject {
    static let shared = Store()

    @Published var shows: [Show] = []
    @Published var error: String?
    @Published var loading = false
    @Published var progress: [Int: Double] = [:]   // episode id -> 0...1 while downloading
    @Published var local: Set<Int> = []
    @Published var macPaused: String?
    @Published var settings: AppSettings?   // why the Mac isn't downloading (hotspot), if it isn't
    /// No route to the server: showing the saved library and playing what's downloaded.
    @Published var offline = false
    /// On a network episodes may download over (Wi-Fi, not cellular or a hotspot).
    var wifi: Bool { networkUp && !meteredNetwork }
    /// Up Next order on this device: episode ids, first plays first.
    @Published private(set) var queueOrder: [Int] =
        UserDefaults.standard.array(forKey: "upNextOrder") as? [Int] ?? []
    /// The server's owner: can change budgets, storage and ad instructions.
    var isOwner: Bool { settings?.is_admin ?? false }
    /// A login key is saved on this device.
    @Published var signedIn = Account.key != nil
    /// Played/keep changes waiting to be sent to the server, oldest first.
    @Published private(set) var pending: [PendingAction] = []

    struct PendingAction: Codable, Equatable { let id: Int; let action: String }

    private let monitor = NWPathMonitor()
    @Published private var networkUp = true
    /// On a phone hotspot, cellular or a Low Data Mode network: episode downloads wait for Wi-Fi.
    @Published private(set) var meteredNetwork = false

    /// The last library from the server, beside the Episodes folder.
    static let cacheFile: URL = Store.folder.deletingLastPathComponent().appendingPathComponent("library.json")

    static let folder: URL = {
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Episodes", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        var d = dir
        try? d.setResourceValues(values)
        return dir
    }()

    static func file(for id: Int) -> URL { folder.appendingPathComponent("\(id).mp3") }

    /// Space used by downloaded episodes on this phone.
    var localBytes: Int64 {
        local.reduce(0) { total, id in
            let size = (try? FileManager.default.attributesOfItem(atPath: Store.file(for: id).path)[.size]) as? Int64
            return total + (size ?? 0)
        }
    }

    init() {
        scanLocal()
        pending = (UserDefaults.standard.data(forKey: "pendingActions"))
            .flatMap { try? JSONDecoder().decode([PendingAction].self, from: $0) } ?? []
        loadCache()
        startMonitor()
    }

    /// Show the saved library straight away, before (or without) the server answering.
    private func loadCache() {
        guard let data = try? Data(contentsOf: Store.cacheFile),
              let lib = try? JSONDecoder().decode(Library.self, from: data) else { return }
        apply(lib)
    }

    private func apply(_ lib: Library) {
        shows = lib.shows
        settings = lib.settings
        macPaused = (lib.network?.ok == false) ? lib.network?.reason : nil
        for p in pending { applyLocally(p) }  // changes the server hasn't heard about yet
        syncQueue()
    }

    /// Notice losing and regaining the network: go offline at once instead of waiting for
    /// a timeout, and sync as soon as it's back.
    private func startMonitor() {
        monitor.pathUpdateHandler = { [weak self] path in
            let up = path.status == .satisfied
            let metered = up && Store.isMetered(path)
            Task { @MainActor in await self?.networkChanged(up: up, metered: metered) }
        }
        monitor.start(queue: DispatchQueue(label: "com.zmarra.monolisten.network"))
    }

    private func networkChanged(up: Bool, metered: Bool) async {
        let wasDown = !networkUp
        let wasMetered = meteredNetwork
        networkUp = up
        meteredNetwork = metered
        if metered && !wasMetered {
            // Stop anything already downloading; it starts again on Wi-Fi.
            Downloader.shared.cancelAll()
            fallbacks.keys.forEach(cancelFallback)
            progress = [:]
        } else if up && wasMetered && !metered {
            syncDownloads()
        }
        if !up {
            offline = true
        } else if wasDown || offline {
            await refresh()
        }
    }

    /// A phone hotspot, cellular, or a network with Low Data Mode on. macOS and iOS mark an
    /// iPhone/iPad Personal Hotspot as expensive; as a backup, iPhone hotspots hand out
    /// addresses in 172.20.10.0/28, so an address there on the interface in use counts too.
    nonisolated static func isMetered(_ path: NWPath) -> Bool {
        if path.isExpensive || path.isConstrained || path.usesInterfaceType(.cellular) { return true }
        guard let name = path.availableInterfaces.first(where: { path.usesInterfaceType($0.type) })?.name
        else { return false }
        return ipv4Addresses(of: name).contains { $0 & 0xFFFF_FFF0 == 0xAC14_0A00 }  // 172.20.10.0/28
    }

    /// IPv4 addresses (host byte order) of one network interface, e.g. "en0".
    nonisolated private static func ipv4Addresses(of interface: String) -> [UInt32] {
        var head: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&head) == 0, let first = head else { return [] }
        defer { freeifaddrs(head) }
        var found: [UInt32] = []
        for ptr in sequence(first: first, next: { $0.pointee.ifa_next }) {
            let ifa = ptr.pointee
            guard let addr = ifa.ifa_addr, addr.pointee.sa_family == UInt8(AF_INET),
                  String(cString: ifa.ifa_name) == interface else { continue }
            let v4 = addr.withMemoryRebound(to: sockaddr_in.self, capacity: 1) { $0.pointee.sin_addr.s_addr }
            found.append(UInt32(bigEndian: v4))
        }
        return found
    }

    var allEpisodes: [(show: Show, episode: Episode)] {
        shows.flatMap { s in s.episodes.map { (s, $0) } }
    }

    /// A copy on this phone that stays although the server isn't offering the episode right now:
    /// it's being cut again for someone else, or its audio has been cleaned up there.
    func isKeptCopy(_ ep: Episode) -> Bool { local.contains(ep.id) && (ep.phone_keep ?? false) }

    /// Cut, wanted on the phone (or already kept on it) and not yet played, newest first.
    private var ready: [(show: Show, episode: Episode)] {
        allEpisodes.filter { !$0.episode.played
            && (($0.episode.status == "done" && ($0.episode.phone_wanted ?? true)) || isKeptCopy($0.episode)) }
            .sorted { ($0.episode.processed_at ?? "") > ($1.episode.processed_at ?? "") }
    }

    /// Ready to listen, in your queue order (offline: only what's downloaded).
    var upNext: [(show: Show, episode: Episode)] {
        let rank = Dictionary(queueOrder.enumerated().map { ($1, $0) }, uniquingKeysWith: { a, _ in a })
        return ready.filter { !offline || local.contains($0.episode.id) }
            .sorted { (rank[$0.episode.id] ?? -1) < (rank[$1.episode.id] ?? -1) }
    }

    var inProgress: [(show: Show, episode: Episode)] {
        allEpisodes.filter { ["new", "processing", "cancelling", "failed", "budget"].contains($0.episode.status) }
    }

    // MARK: Up Next queue (kept on this device)

    /// New episodes join the queue at the top (default) or the bottom.
    static var newEpisodesOnTop: Bool { UserDefaults.standard.object(forKey: "newEpisodesOnTop") as? Bool ?? true }

    /// Add newly ready episodes to the queue and drop ones that are played or gone.
    private func syncQueue() {
        guard !shows.isEmpty else { return }
        let items = ready.map(\.episode.id)
        let ids = Set(items)
        var order = queueOrder.filter { ids.contains($0) }
        let known = Set(order)
        let added = items.filter { !known.contains($0) }   // newest first
        order = Store.newEpisodesOnTop ? added + order : order + added.reversed()
        setQueue(order)
    }

    private func setQueue(_ order: [Int]) {
        guard order != queueOrder else { return }
        queueOrder = order
        UserDefaults.standard.set(order, forKey: "upNextOrder")
    }

    /// Drag to reorder: offsets are positions in `upNext` as shown.
    func moveQueue(from source: IndexSet, to destination: Int) {
        var shown = upNext.map(\.episode.id)
        shown.move(fromOffsets: source, toOffset: destination)
        // Put the shown episodes back into the slots they held, so hidden ones keep their place.
        let shownSet = Set(shown)
        var next = shown.makeIterator()
        setQueue(queueOrder.map { shownSet.contains($0) ? (next.next() ?? $0) : $0 })
    }

    func moveToTop(_ id: Int) {
        guard queueOrder.contains(id) else { return }
        setQueue([id] + queueOrder.filter { $0 != id })
    }

    /// Right after what's playing now (or at the top if nothing in the queue is playing).
    func playNext(_ id: Int) {
        guard queueOrder.contains(id), id != Player.shared.current?.id else { return }
        var order = queueOrder.filter { $0 != id }
        let at = Player.shared.current.flatMap { order.firstIndex(of: $0.id) }.map { $0 + 1 } ?? 0
        order.insert(id, at: at)
        setQueue(order)
    }

    /// Put the whole queue in date order. Episodes that arrive later still join at the top
    /// or bottom, as set in Settings.
    func sortQueue(newestFirst: Bool) {
        let newest = ready.map(\.episode.id)
        setQueue(newestFirst ? newest : newest.reversed())
    }

    /// Play Last.
    func moveToBottom(_ id: Int) {
        guard queueOrder.contains(id) else { return }
        setQueue(queueOrder.filter { $0 != id } + [id])
    }

    /// The downloaded episode that follows `id` in the queue, or the first one.
    func next(after id: Int) -> Episode? {
        let items = upNext.map(\.episode).filter { local.contains($0.id) }
        if let i = items.firstIndex(where: { $0.id == id }), i + 1 < items.count { return items[i + 1] }
        return items.first { $0.id != id }
    }

    /// Episodes downloading to this phone, or waiting to.
    var downloading: [(show: Show, episode: Episode)] {
        let waiting = meteredNetwork ? Set(upNext.map(\.episode.id)).subtracting(local) : []
        return allEpisodes.filter { progress[$0.episode.id] != nil || waiting.contains($0.episode.id) }
    }

    func show(of episode: Episode) -> Show? {
        shows.first { $0.episodes.contains { $0.id == episode.id } }
    }

    func scanLocal() {
        let files = (try? FileManager.default.contentsOfDirectory(atPath: Store.folder.path)) ?? []
        local = Set(files.compactMap { Int($0.replacingOccurrences(of: ".mp3", with: "")) })
    }

    func refresh() async {
        guard signedIn else { return }
        guard networkUp else {
            offline = true
            return
        }
        loading = true
        defer { loading = false }
        await flushPending()
        let data: Data
        do {
            data = try await API.libraryData()
        } catch {
            if API.isRejection(error), (error as NSError).code == 404 {
                signOut()  // the key was revoked or replaced
                return
            }
            offline = true
            // With a saved library the offline note is enough; without one, say why it's empty.
            self.error = shows.isEmpty
                ? "Can't reach the MonoListen server. (\(error.localizedDescription))"
                : nil
            return
        }
        offline = false
        do {
            let lib = try JSONDecoder().decode(Library.self, from: data)
            try? data.write(to: Store.cacheFile, options: .atomic)
            apply(lib)
            error = nil
        } catch {
            self.error = "The server sent something this app doesn't understand. (\(error.localizedDescription))"
            return
        }
        syncDownloads()
    }

    func didSignIn() async {
        signedIn = true
        await refresh()
    }

    /// Forget the login key and everything that belonged to it on this device.
    func signOut() {
        Account.signOut()
        Player.shared.stop()
        for id in local { try? FileManager.default.removeItem(at: Store.file(for: id)) }
        try? FileManager.default.removeItem(at: Store.cacheFile)
        UserDefaults.standard.removeObject(forKey: "pendingActions")
        UserDefaults.standard.removeObject(forKey: "upNextOrder")
        queueOrder = []
        pending = []
        shows = []
        settings = nil
        local = []
        error = nil
        signedIn = false
    }

    // MARK: changes that work offline

    /// Played / keep / unkeep: shows on the phone at once, reaches the server now or later.
    func send(_ id: Int, _ action: String) async {
        let item = PendingAction(id: id, action: action)
        applyLocally(item)
        // Already offline, or older changes still waiting: queue it so the order is kept.
        if offline || !pending.isEmpty {
            enqueue(item)
            return
        }
        do {
            try await API.episode(id, action)
        } catch {
            if !API.isRejection(error) { enqueue(item) }
        }
    }

    private func enqueue(_ item: PendingAction) {
        // Keep and unkeep cancel each other out; played only needs sending once.
        pending.removeAll { $0.id == item.id && ($0.action == item.action || (["keep", "unkeep"].contains($0.action) && ["keep", "unkeep"].contains(item.action))) }
        pending.append(item)
        savePending()
    }

    private func savePending() {
        UserDefaults.standard.set(try? JSONEncoder().encode(pending), forKey: "pendingActions")
    }

    /// Send queued changes in order. Stops at the first one the server can't be reached for.
    private var flushing = false

    private func flushPending() async {
        guard !flushing else { return }
        flushing = true
        defer { flushing = false }
        while let next = pending.first {
            do {
                try await API.episode(next.id, next.action)
            } catch {
                if !API.isRejection(error) { return }  // still unreachable: try again later
            }
            if let i = pending.firstIndex(of: next) { pending.remove(at: i) }
            savePending()
        }
    }

    private func applyLocally(_ item: PendingAction) {
        for si in shows.indices {
            guard let ei = shows[si].episodes.firstIndex(where: { $0.id == item.id }) else { continue }
            switch item.action {
            case "played": shows[si].episodes[ei].played = true
            case "keep": shows[si].episodes[ei].keep = true
            case "unkeep": shows[si].episodes[ei].keep = false
            default: break
            }
        }
    }

    /// Download everything new, and delete files the server says this phone is done with:
    /// played, expired or removed by you, following each show's "Keep downloads" settings.
    func syncDownloads() {
        let keepSet = Set(allEpisodes.map(\.episode)
            .filter { $0.phone_keep ?? $0.phone_wanted ?? ($0.status == "done") }
            .map(\.id))
        for id in local where !keepSet.contains(id) && Player.shared.current?.id != id {
            try? FileManager.default.removeItem(at: Store.file(for: id))
            local.remove(id)
        }
        // Never download episodes on a hotspot or cellular: they wait for regular Wi-Fi.
        guard !meteredNetwork else { return }
        let wanted = Dictionary(uniqueKeysWithValues: upNext.map { ($0.episode.id, $0.episode) })
        for (id, ep) in wanted where !local.contains(id) && progress[id] == nil {
            if let url = ep.mediaURL {
                progress[id] = 0
                Downloader.shared.start(url, id: id)
            }
        }
    }

    func downloadFinished(id: Int, tempFile: URL) {
        let dest = Store.file(for: id)
        try? FileManager.default.removeItem(at: dest)
        do {
            try FileManager.default.moveItem(at: tempFile, to: dest)
            local.insert(id)
            notifyReady(id)
        } catch {
            self.error = "Couldn't save a download: \(error.localizedDescription)"
        }
        progress[id] = nil
    }

    func downloadProgress(id: Int, _ p: Double) {
        guard progress[id] != nil else { return }  // cancelled: a late update must not bring it back
        progress[id] = p
    }

    private var retried: Set<Int> = []
    private var fallbacks: [Int: Task<Void, Never>] = [:]

    private func cancelFallback(_ id: Int) {
        guard let task = fallbacks.removeValue(forKey: id) else { return }
        task.cancel()
        retried.remove(id)
    }

    /// "New episode ready" notification, only when the app isn't open in front of you.
    private func notifyReady(_ id: Int) {
        guard UIApplication.shared.applicationState != .active,
              let item = allEpisodes.first(where: { $0.episode.id == id }) else { return }
        let content = UNMutableNotificationContent()
        content.title = item.show.title
        content.body = "Ready to play, ads cut: \(item.episode.title)"
        content.sound = .default
        UNUserNotificationCenter.current().add(
            UNNotificationRequest(identifier: "ready-\(id)", content: content, trigger: nil))
    }

    /// Background downloads can fail (or never start, e.g. in the simulator).
    /// Fall back once to a normal download while the app is open.
    func downloadFailed(id: Int) {
        guard !meteredNetwork, !retried.contains(id),
              let url = upNext.first(where: { $0.episode.id == id })?.episode.mediaURL else {
            progress[id] = nil
            return
        }
        retried.insert(id)
        progress[id] = 0
        fallbacks[id] = Task {
            do {
                let cfg = URLSessionConfiguration.default
                cfg.allowsExpensiveNetworkAccess = false
                cfg.allowsConstrainedNetworkAccess = false
                let (tmp, resp) = try await URLSession(configuration: cfg).download(from: url)
                try API.check(resp, Data())
                guard !Task.isCancelled else { return }
                fallbacks[id] = nil
                downloadFinished(id: id, tempFile: tmp)
            } catch {
                guard !Task.isCancelled else { return }  // moved onto a hotspot, or you cancelled it
                fallbacks[id] = nil
                progress[id] = nil
                self.error = "Download failed: \(error.localizedDescription)"
            }
        }
    }

    func markPlayed(_ ep: Episode) async {
        await send(ep.id, "played")
        if !offline { await refresh() }
    }

    func toggleKeep(_ ep: Episode) async {
        await send(ep.id, ep.keep ? "unkeep" : "keep")
        if !offline { await refresh() }
    }

    /// Bring back an episode from history (downloads again, or re-cuts first if needed).
    func redownload(_ ep: Episode) async {
        try? await API.episode(ep.id, "redownload")
        await refresh()
    }

    /// Stop an episode that's being cut on the Mac or downloaded to this phone.
    func cancel(_ ep: Episode) async {
        Downloader.shared.cancel(id: ep.id)
        cancelFallback(ep.id)
        progress[ep.id] = nil
        try? await API.episode(ep.id, "cancel")
        await refresh()
    }

    func recut(_ ep: Episode) async {
        try? await API.episode(ep.id, "recut")
        await refresh()
    }

    func retry(_ ep: Episode) async {
        try? await API.episode(ep.id, "retry")
        await refresh()
    }

    func unsubscribe(_ show: Show) async {
        try? await API.unsubscribe(show.id)
        await refresh()
    }
}

/// Background downloads that keep going when the app is closed.
final class Downloader: NSObject, URLSessionDownloadDelegate {
    static let shared = Downloader()
    private lazy var session: URLSession = {
        let cfg = URLSessionConfiguration.background(withIdentifier: "com.zmarra.monolisten.downloads")
        cfg.sessionSendsLaunchEvents = true
        cfg.isDiscretionary = false
        // Episodes only download on Wi-Fi, never over cellular or a hotspot.
        cfg.allowsExpensiveNetworkAccess = false
        cfg.allowsConstrainedNetworkAccess = false
        return URLSession(configuration: cfg, delegate: self, delegateQueue: nil)
    }()

    func cancel(id: Int) {
        session.getAllTasks { tasks in
            tasks.filter { $0.taskDescription == String(id) }.forEach { $0.cancel() }
        }
    }

    func cancelAll() {
        session.getAllTasks { tasks in tasks.forEach { $0.cancel() } }
    }

    func start(_ url: URL, id: Int) {
        let task = session.downloadTask(with: url)
        task.taskDescription = String(id)
        task.resume()
    }

    func urlSession(_ s: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
        guard let id = Int(downloadTask.taskDescription ?? "") else { return }
        if let http = downloadTask.response as? HTTPURLResponse, http.statusCode != 200 {
            Task { @MainActor in Store.shared.downloadFailed(id: id) }
            return
        }
        // The temp file is deleted when this method returns, so move it first.
        let keep = FileManager.default.temporaryDirectory.appendingPathComponent("\(id)-\(UUID()).mp3")
        try? FileManager.default.moveItem(at: location, to: keep)
        Task { @MainActor in Store.shared.downloadFinished(id: id, tempFile: keep) }
    }

    func urlSession(_ s: URLSession, downloadTask: URLSessionDownloadTask, didWriteData _: Int64,
                    totalBytesWritten: Int64, totalBytesExpectedToWrite: Int64) {
        guard let id = Int(downloadTask.taskDescription ?? ""), totalBytesExpectedToWrite > 0 else { return }
        let p = Double(totalBytesWritten) / Double(totalBytesExpectedToWrite)
        Task { @MainActor in Store.shared.downloadProgress(id: id, p) }
    }

    func urlSession(_ s: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard let error, let id = Int(task.taskDescription ?? "") else { return }
        if (error as? URLError)?.code == .cancelled { return }  // you cancelled it
        Task { @MainActor in Store.shared.downloadFailed(id: id) }
    }

    func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
        DispatchQueue.main.async {
            AppDelegate.backgroundCompletion?()
            AppDelegate.backgroundCompletion = nil
        }
    }
}
