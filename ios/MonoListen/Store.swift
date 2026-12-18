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
    /// The server's owner: can change budgets, storage and ad instructions.
    var isOwner: Bool { settings?.is_admin ?? false }
    /// A login key is saved on this device.
    @Published var signedIn = Account.key != nil
    /// Played/keep changes waiting to be sent to the server, oldest first.
    @Published private(set) var pending: [PendingAction] = []

    struct PendingAction: Codable, Equatable { let id: Int; let action: String }

    /// Your own Up Next order (episode ids, first plays first), kept on this device.
    /// Empty means newest first. Episodes that arrive later go to the end.
    @Published private(set) var queueOrder: [Int] =
        UserDefaults.standard.array(forKey: "upNextOrder") as? [Int] ?? []

    private let monitor = NWPathMonitor()
    private var networkUp = true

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
    }

    /// Notice losing and regaining the network: go offline at once instead of waiting for
    /// a timeout, and sync as soon as it's back.
    private func startMonitor() {
        monitor.pathUpdateHandler = { [weak self] path in
            let up = path.status == .satisfied
            Task { @MainActor in
                guard let self else { return }
                let wasDown = !self.networkUp
                self.networkUp = up
                if !up {
                    self.offline = true
                } else if wasDown || self.offline {
                    await self.refresh()
                }
            }
        }
        monitor.start(queue: DispatchQueue(label: "com.zmarra.monolisten.network"))
    }

    var allEpisodes: [(show: Show, episode: Episode)] {
        shows.flatMap { s in s.episodes.map { (s, $0) } }
    }

    /// Ready to listen: processed on the Mac and not yet played (offline: only what's downloaded).
    /// In your own order once you've arranged it, otherwise newest first.
    var upNext: [(show: Show, episode: Episode)] {
        let ready = allEpisodes.filter { $0.episode.status == "done" && !$0.episode.played && ($0.episode.phone_wanted ?? true)
                                         && (!offline || local.contains($0.episode.id)) }
            .sorted { ($0.episode.processed_at ?? "") > ($1.episode.processed_at ?? "") }
        guard !queueOrder.isEmpty else { return ready }
        let rank = Dictionary(queueOrder.enumerated().map { ($1, $0) }, uniquingKeysWith: { a, _ in a })
        let placed = ready.filter { rank[$0.episode.id] != nil }
            .sorted { rank[$0.episode.id]! < rank[$1.episode.id]! }
        let arrived = Array(ready.filter { rank[$0.episode.id] == nil }.reversed())  // oldest of the new ones first
        return placed + arrived
    }

    // MARK: Up Next order

    /// Drag to reorder in the Up Next list.
    func moveUpNext(from source: IndexSet, to destination: Int) {
        var ids = upNext.map(\.episode.id)
        ids.move(fromOffsets: source, toOffset: destination)
        saveOrder(ids)
    }

    /// Right after what's playing now (or at the top if nothing in the list is playing).
    func playNext(_ ep: Episode) {
        var ids = upNext.map(\.episode.id).filter { $0 != ep.id }
        let at = Player.shared.current.flatMap { cur in ids.firstIndex(of: cur.id).map { $0 + 1 } } ?? 0
        ids.insert(ep.id, at: at)
        saveOrder(ids)
    }

    func playLast(_ ep: Episode) {
        saveOrder(upNext.map(\.episode.id).filter { $0 != ep.id } + [ep.id])
    }

    /// Newest first forgets your own order; oldest first saves it as your order.
    func sortUpNext(newestFirst: Bool) {
        if newestFirst {
            queueOrder = []
            UserDefaults.standard.removeObject(forKey: "upNextOrder")
        } else {
            queueOrder = []  // rank by date first, then save that order
            saveOrder(Array(upNext.map(\.episode.id).reversed()))
        }
    }

    /// Save the visible order. Episodes hidden right now (offline, not downloaded) keep their
    /// place after it, and ids of episodes that are gone are dropped.
    private func saveOrder(_ visible: [Int]) {
        let known = Set(allEpisodes.map(\.episode.id))
        let shown = Set(visible)
        let order = visible + queueOrder.filter { !shown.contains($0) && known.contains($0) }
        queueOrder = order
        UserDefaults.standard.set(order, forKey: "upNextOrder")
    }

    var inProgress: [(show: Show, episode: Episode)] {
        allEpisodes.filter { ["new", "processing", "cancelling", "failed", "budget"].contains($0.episode.status) }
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
        pending = []
        queueOrder = []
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

    /// Download everything new, and delete files once the Mac has removed the episode
    /// (which follows each show's "Keep downloads" setting).
    func syncDownloads() {
        // Keep what the Mac says belongs on the phone (each show's Keep downloads settings).
        let keepSet = Set(allEpisodes.filter { $0.episode.phone_wanted ?? ($0.episode.status == "done") }
            .map(\.episode.id))
        for id in local where !keepSet.contains(id) && Player.shared.current?.id != id {
            try? FileManager.default.removeItem(at: Store.file(for: id))
            local.remove(id)
        }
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

    private var retried: Set<Int> = []

    /// Background downloads can fail (or never start, e.g. in the simulator).
    /// Fall back once to a normal download while the app is open.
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

    func downloadFailed(id: Int) {
        guard !retried.contains(id),
              let url = upNext.first(where: { $0.episode.id == id })?.episode.mediaURL else {
            progress[id] = nil
            return
        }
        retried.insert(id)
        progress[id] = 0
        Task {
            do {
                let cfg = URLSessionConfiguration.default
                cfg.allowsExpensiveNetworkAccess = false
                cfg.allowsConstrainedNetworkAccess = false
                let (tmp, resp) = try await URLSession(configuration: cfg).download(from: url)
                try API.check(resp, Data())
                downloadFinished(id: id, tempFile: tmp)
            } catch {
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
        Task { @MainActor in Store.shared.progress[id] = p }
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
