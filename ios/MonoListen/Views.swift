import SwiftUI

struct RootView: View {
    @EnvironmentObject var store: Store
    @EnvironmentObject var player: Player
    @State private var showPlayer = false

    var body: some View {
        if store.signedIn { tabs } else { SignInView() }
    }

    var tabs: some View {
        TabView {
            NavigationStack { UpNextView() }
                .tabItem { Label("Up Next", systemImage: "list.bullet") }
            NavigationStack { ShowsView() }
                .tabItem { Label("Shows", systemImage: "square.stack") }
            NavigationStack { DownloadsView() }
                .tabItem { Label("Downloads", systemImage: "arrow.down.circle") }
                .badge(activeCount)
            NavigationStack { SettingsView() }
                .tabItem { Label("Settings", systemImage: "gearshape") }
        }
        .safeAreaInset(edge: .bottom) {
            if player.current != nil {
                MiniPlayer().onTapGesture { showPlayer = true }
                    .padding(.bottom, 52)
            }
        }
        .sheet(isPresented: $showPlayer) { PlayerView() }
    }

    /// Downloads to this phone plus episodes being cut or waiting on the server.
    var activeCount: Int {
        store.downloading.count + (store.offline ? 0 : store.inProgress.filter { $0.episode.status != "failed" }.count)
    }
}

// MARK: - Up Next

struct UpNextView: View {
    @EnvironmentObject var store: Store
    @State private var openShow: Show?

    var body: some View {
        List {
            if let err = store.error {
                Text(err).font(.footnote).foregroundStyle(.red)
            }
            if store.offline { OfflineNote() }
            if store.meteredNetwork && !store.offline && store.upNext.contains(where: { !store.local.contains($0.episode.id) }) {
                Label("On a hotspot or cellular. Downloads wait for Wi-Fi.", systemImage: "personalhotspot")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            if store.upNext.isEmpty && store.error == nil && !store.offline {
                Text(store.loading && store.shows.isEmpty
                     ? "Loading..." : "Nothing new. New episodes appear here once the server has cut the ads.")
                    .foregroundStyle(.secondary)
            }
            ForEach(store.upNext, id: \.episode.id) { item in
                EpisodeRow(show: item.show, episode: item.episode, inUpNext: true) { openShow = item.show }
            }
            .onMove { store.moveQueue(from: $0, to: $1) }
        }
        .navigationTitle("Up Next")
        .navigationDestination(item: $openShow) { show in ShowDetail(showID: show.id) }
        .toolbar {
            if store.upNext.count > 1 {
                ToolbarItem(placement: .topBarLeading) {
                    Menu {
                        Button("Newest First") { store.sortQueue(newestFirst: true) }
                        Button("Oldest First") { store.sortQueue(newestFirst: false) }
                    } label: {
                        Label("Sort", systemImage: "arrow.up.arrow.down")
                    }
                }
                ToolbarItem(placement: .topBarTrailing) { EditButton() }
            }
        }
        .refreshable { await store.refresh() }
    }
}

// MARK: - Downloads

/// Everything in motion: downloads to this phone and episodes the server is working on.
struct DownloadsView: View {
    @EnvironmentObject var store: Store

    var body: some View {
        List {
            if store.offline {
                OfflineNote()
            } else if let why = store.macPaused {
                Label("The server is paused: \(why). It resumes on regular Wi-Fi.", systemImage: "wifi.exclamationmark")
                    .font(.footnote).foregroundStyle(.orange)
            }
            Section("Downloading to This iPhone") {
                if store.downloading.isEmpty {
                    Text("None").foregroundStyle(.secondary)
                }
                ForEach(store.downloading, id: \.episode.id) { item in
                    DownloadRow(show: item.show, episode: item.episode)
                }
            }
            if !store.offline {
                Section("On the Server") {
                    let working = serverWork
                    if working.isEmpty {
                        Text("None").foregroundStyle(.secondary)
                    }
                    ForEach(working, id: \.episode.id) { item in
                        QueueRow(show: item.show, episode: item.episode)
                    }
                }
            }
            Section("On This iPhone") {
                LabeledContent("Episodes", value: "\(store.local.count)")
                LabeledContent("Storage", value: bytes(store.localBytes))
            }
        }
        .navigationTitle("Downloads")
        .refreshable { await store.refresh() }
    }

    /// Cutting now first, then waiting, then failed.
    var serverWork: [(show: Show, episode: Episode)] {
        let rank = ["processing": 0, "cancelling": 1, "new": 2, "budget": 3, "failed": 4]
        return store.inProgress.enumerated()
            .sorted { (rank[$0.element.episode.status] ?? 9, $0.offset) < (rank[$1.element.episode.status] ?? 9, $1.offset) }
            .map(\.element)
    }
}

struct DownloadRow: View {
    @EnvironmentObject var store: Store
    let show: Show
    let episode: Episode

    var body: some View {
        HStack(spacing: 12) {
            Artwork(url: episode.imageURL ?? URL(string: show.image), size: 44)
            VStack(alignment: .leading, spacing: 4) {
                Text(show.title).font(.caption).foregroundStyle(.secondary)
                Text(episode.title).font(.subheadline).lineLimit(2)
                DownloadStatus(progress: store.progress[episode.id] ?? 0)
            }
            Spacer()
            Button { Task { await store.cancel(episode) } } label: {
                Image(systemName: "xmark.circle.fill").font(.title3).foregroundStyle(.secondary)
            }
            .buttonStyle(.borderless)
            .accessibilityLabel("Cancel download")
        }
    }
}

/// Progress of one download, or why it isn't moving.
struct DownloadStatus: View {
    @EnvironmentObject var store: Store
    let progress: Double

    var body: some View {
        if !store.wifi {
            Label("Waiting for Wi-Fi", systemImage: "wifi.slash").font(.caption).foregroundStyle(.orange)
        } else if progress > 0 {
            HStack(spacing: 8) {
                ProgressView(value: progress).frame(maxWidth: 140)
                Text("\(Int(progress * 100))%").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
            }
        } else {
            Label("Starting", systemImage: "arrow.down.circle").font(.caption).foregroundStyle(.secondary)
        }
    }
}

/// Shown instead of a spinner when the server can't be reached.
struct OfflineNote: View {
    @EnvironmentObject var store: Store

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Label(store.local.isEmpty ? "Offline. Nothing is downloaded on this iPhone yet."
                                      : "Offline, showing downloaded episodes",
                  systemImage: "wifi.slash")
            if !store.pending.isEmpty {
                Text("\(store.pending.count) change(s) will sync when the server is back.")
                    .font(.caption2)
            }
        }
        .font(.footnote).foregroundStyle(.secondary)
    }
}

struct EpisodeRow: View {
    @EnvironmentObject var store: Store
    @EnvironmentObject var player: Player
    let show: Show
    let episode: Episode
    /// In the Up Next queue: a shorter row, plus Play Next, Play Last and the long-press menu.
    var inUpNext = false
    var goToShow: () -> Void = {}
    @State private var showDetail = false
    @State private var confirmPlayed = false

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            HStack(alignment: .top, spacing: 12) {
                Artwork(url: episode.imageURL ?? URL(string: show.image), size: 56)
                VStack(alignment: .leading, spacing: 4) {
                    Text(show.title).font(.caption).foregroundStyle(.secondary)
                    Text(episode.title).font(.subheadline.weight(.semibold)).lineLimit(inUpNext ? 2 : 3)
                    if !inUpNext && !episode.description.isEmpty {
                        Text(episode.description).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                    }
                    HStack(spacing: 6) {
                        Text([shortDate(episode.published), minutes(episode.duration),
                              episode.size.map { bytes(Int64($0)) } ?? "",
                              episode.adMinutes > 0.05 ? String(format: "%.1f min ads cut", episode.adMinutes) : "",
                              episode.played ? "Played" : ""]
                                .filter { !$0.isEmpty }.joined(separator: " · "))
                        if episode.keep { Image(systemName: "pin.fill") }
                    }
                    .font(.caption).foregroundStyle(.secondary)
                    downloadState
                }
                Spacer(minLength: 0)
            }
            .contentShape(Rectangle())
            .onTapGesture { player.play(episode) }
            .accessibilityAddTraits(.isButton)
            VStack(spacing: 10) {
                Button { showDetail = true } label: {
                    Image(systemName: "info.circle").font(.title3).foregroundStyle(.secondary)
                }
                .buttonStyle(.borderless)
                .accessibilityLabel("Episode details")
                if player.current?.id == episode.id {
                    Image(systemName: player.isPlaying ? "speaker.wave.2.fill" : "pause.fill")
                        .foregroundStyle(.tint)
                }
            }
        }
        .sheet(isPresented: $showDetail) { EpisodeDetailView(episode: episode, showTitle: show.title) }
        // Played episodes are deleted, so one long swipe isn't enough, and one you're part way
        // through asks first.
        .swipeActions(edge: .trailing, allowsFullSwipe: false) {
            Button("Played") { markPlayed() }.tint(.green)
            if inUpNext {
                Button { store.playNext(episode.id) } label: {
                    Label("Play Next", systemImage: "text.line.first.and.arrowtriangle.forward")
                }
                .tint(.indigo)
                Button { store.moveToBottom(episode.id) } label: {
                    Label("Play Last", systemImage: "text.line.last.and.arrowtriangle.forward")
                }
                .tint(.purple)
            }
        }
        .modifier(QueueMenu(shown: inUpNext, episode: episode, goToShow: goToShow, markPlayed: markPlayed))
        .confirmationDialog("You haven't finished this episode. Played episodes are removed from your downloads.",
                            isPresented: $confirmPlayed, titleVisibility: .visible) {
            Button("Mark as Played") { Task { await store.markPlayed(episode) } }
        }
        .swipeActions(edge: .leading) {
            Button(episode.keep ? "Unkeep" : "Keep") { Task { await store.toggleKeep(episode) } }
                .tint(.orange)
            Button("Re-cut") { Task { await store.recut(episode) } }.tint(.blue)
        }
    }

    private func markPlayed() {
        if player.isPartHeard(episode) {
            confirmPlayed = true
        } else {
            Task { await store.markPlayed(episode) }
        }
    }

    @ViewBuilder var downloadState: some View {
        if let p = store.progress[episode.id] {
            HStack {
                DownloadStatus(progress: p)
                Button { Task { await store.cancel(episode) } } label: {
                    Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary)
                }
                .buttonStyle(.borderless)
                .accessibilityLabel("Cancel download")
            }
        } else if !store.local.contains(episode.id) && !episode.played {
            Text("Not downloaded yet (downloads on Wi-Fi)").font(.caption2).foregroundStyle(.orange)
        }
    }
}

/// The long-press menu on an Up Next episode.
struct QueueMenu: ViewModifier {
    @EnvironmentObject var store: Store
    let shown: Bool
    let episode: Episode
    let goToShow: () -> Void
    let markPlayed: () -> Void

    func body(content: Content) -> some View {
        if shown {
            content.contextMenu {
                Button { store.playNext(episode.id) } label: {
                    Label("Play Next", systemImage: "text.line.first.and.arrowtriangle.forward")
                }
                Button { store.moveToTop(episode.id) } label: {
                    Label("Move to Top", systemImage: "arrow.up.to.line")
                }
                Button { store.moveToBottom(episode.id) } label: {
                    Label("Move to Bottom", systemImage: "arrow.down.to.line")
                }
                Button(action: goToShow) { Label("Go to Show", systemImage: "square.stack") }
                Button(action: markPlayed) { Label("Mark as Played", systemImage: "checkmark.circle") }
            }
        } else {
            content
        }
    }
}

/// An episode that isn't on the phone: tap the button to download it, or to cut and download it.
struct CatalogRow: View {
    @EnvironmentObject var store: Store
    let episode: Episode
    let action: String
    let icon: String
    @State private var asked = false
    @State private var showDetail = false

    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(episode.title).font(.subheadline).lineLimit(2)
                if !episode.description.isEmpty {
                    Text(episode.description).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                }
                Text([shortDate(episode.published), minutes(episode.duration),
                      episode.size.map { bytes(Int64($0)) } ?? "", episode.played ? "Played" : ""]
                        .filter { !$0.isEmpty }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary)
            }
            .contentShape(Rectangle())
            .onTapGesture { showDetail = true }
            Spacer()
            Button {
                asked = true
                Task { await store.redownload(episode) }
            } label: {
                Image(systemName: asked ? "checkmark.circle" : icon).font(.title2)
            }
            .buttonStyle(.borderless)
            .disabled(asked)
            .accessibilityLabel(action)
        }
        .sheet(isPresented: $showDetail) {
            EpisodeDetailView(episode: episode, showTitle: store.show(of: episode)?.title ?? "")
        }
    }
}

// MARK: - Episode details

struct EpisodeDetailView: View {
    @EnvironmentObject var store: Store
    @EnvironmentObject var player: Player
    @Environment(\.dismiss) var dismiss
    let episode: Episode
    let showTitle: String
    @State private var description: String?
    @State private var reporting = false
    @State private var requested = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(alignment: .top, spacing: 14) {
                        Artwork(url: episode.imageURL ?? URL(string: store.show(of: episode)?.image ?? ""), size: 88)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(showTitle).font(.caption).foregroundStyle(.secondary)
                            Text(episode.title).font(.headline)
                        }
                    }
                    Text([shortDate(episode.published), minutes(episode.duration),
                          episode.size.map { bytes(Int64($0)) } ?? "",
                          episode.adMinutes > 0.05 ? String(format: "%.1f min of ads cut", episode.adMinutes) : ""]
                            .filter { !$0.isEmpty }.joined(separator: " · "))
                        .font(.footnote).foregroundStyle(.secondary)
                    actionButton
                    Divider()
                    if let description {
                        Text(description.isEmpty ? "No description." : description)
                            .font(.callout).textSelection(.enabled)
                    } else {
                        ProgressView()
                    }
                    Button { reporting = true } label: {
                        Label("Report a problem with this episode", systemImage: "flag")
                    }
                    .font(.footnote)
                    .padding(.top, 8)
                }
                .padding()
            }
            .toolbar { Button("Done") { dismiss() } }
            .sheet(isPresented: $reporting) { ReportView(episode: episode, position: nil) }
            .task {
                description = episode.description
                if let d = try? await API.episodeDetail(episode.id) { description = d.description }
            }
        }
    }

    @ViewBuilder var actionButton: some View {
        if episode.status == "done" && store.local.contains(episode.id) {
            Button { player.play(episode); dismiss() } label: {
                Label("Play", systemImage: "play.fill").frame(maxWidth: .infinity)
            }.buttonStyle(.borderedProminent)
        } else if episode.status == "done" || episode.status == "skipped" {
            Button {
                requested = true
                Task { await store.redownload(episode) }
            } label: {
                Label(requested ? "Requested" : (episode.status == "done" && (episode.on_mac ?? false)
                                                 ? "Download" : "Cut & download"),
                      systemImage: requested ? "checkmark" : "arrow.down.circle")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .disabled(requested)
        }
    }
}

// MARK: - Report a problem

struct ReportView: View {
    @Environment(\.dismiss) var dismiss
    let episode: Episode?
    let position: Double?
    @State private var text = ""
    @State private var sending = false
    @State private var error: String?

    var body: some View {
        NavigationStack {
            Form {
                if let episode {
                    Section("Episode") {
                        Text(episode.title).font(.footnote)
                        if let position { Text("At \(clock(position))").font(.footnote).foregroundStyle(.secondary) }
                    }
                }
                Section {
                    TextEditor(text: $text).frame(minHeight: 140)
                } header: {
                    Text("What went wrong?")
                } footer: {
                    Text("For example: \"an ad was left in around here\", \"the cut clipped a sentence\", or a bug in the app. Reports go to the server's owner.")
                }
                if let error { Text(error).foregroundStyle(.red).font(.footnote) }
            }
            .navigationTitle("Report a problem")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(sending ? "Sending..." : "Send") {
                        sending = true
                        Task {
                            do {
                                try await API.report(text, episodeID: episode?.id, position: position)
                                dismiss()
                            } catch {
                                self.error = error.localizedDescription
                            }
                            sending = false
                        }
                    }
                    .disabled(text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || sending)
                }
            }
        }
    }
}

// MARK: - Send feedback

struct FeedbackView: View {
    @Environment(\.dismiss) var dismiss
    @State private var text = ""
    @State private var sending = false
    @State private var error: String?

    var body: some View {
        NavigationStack {
            Form {
                Section("Feedback") {
                    TextEditor(text: $text).frame(minHeight: 180)
                }
                if let error { Text(error).foregroundStyle(.red).font(.footnote) }
            }
            .navigationTitle("Send feedback")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(sending ? "Sending..." : "Send") {
                        sending = true
                        Task {
                            do {
                                try await API.feedback(text)
                                dismiss()
                            } catch {
                                self.error = error.localizedDescription
                            }
                            sending = false
                        }
                    }
                    .disabled(text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || sending)
                }
            }
        }
    }
}

struct QueueRow: View {
    @EnvironmentObject var store: Store
    let show: Show
    let episode: Episode

    var body: some View {
        HStack(alignment: .center) {
            details
            Spacer()
            if episode.status != "cancelling" {
                Button { Task { await store.cancel(episode) } } label: {
                    Image(systemName: "xmark.circle.fill").font(.title3).foregroundStyle(.secondary)
                }
                .buttonStyle(.borderless)
                .accessibilityLabel(episode.status == "failed" ? "Dismiss" : "Cancel")
            }
        }
    }

    var details: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(show.title).font(.caption).foregroundStyle(.secondary)
            Text(episode.title).font(.subheadline).lineLimit(2)
            switch episode.status {
            case "cancelling": Label("Cancelling...", systemImage: "xmark").font(.caption).foregroundStyle(.secondary)
            case "processing": Label("Cutting ads now", systemImage: "scissors").font(.caption)
            case "budget":
                Label("Waiting: this month's Claude budget is used up", systemImage: "dollarsign.circle")
                    .font(.caption).foregroundStyle(.orange)
            case "failed":
                HStack {
                    Label("Failed", systemImage: "exclamationmark.triangle").font(.caption).foregroundStyle(.red)
                    Button("Retry") { Task { await store.retry(episode) } }.font(.caption)
                }
            default: Label("Waiting", systemImage: "clock").font(.caption).foregroundStyle(.secondary)
            }
        }
    }
}

// MARK: - Shows

struct ShowsView: View {
    @EnvironmentObject var store: Store
    @State private var subscribing = false
    @State private var adding = false

    var body: some View {
        List {
            ForEach(store.shows) { show in
                NavigationLink(value: show) {
                    HStack(spacing: 12) {
                        Artwork(url: URL(string: show.image), size: 44)
                        VStack(alignment: .leading) {
                            Text(show.title).font(.headline)
                            Text(["youtube": "YouTube", "rumble": "Rumble", "inbox": "Single episodes you added"][show.kind] ?? "Podcast")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
                .swipeActions {
                    if show.kind != "inbox" {
                        Button("Unsubscribe", role: .destructive) { Task { await store.unsubscribe(show) } }
                    }
                }
            }
        }
        .navigationTitle("Shows")
        .navigationDestination(for: Show.self) { show in ShowDetail(showID: show.id) }
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Menu {
                    Button { subscribing = true } label: { Label("Subscribe to a Show", systemImage: "square.stack") }
                    Button { adding = true } label: { Label("Add an Episode Link", systemImage: "link") }
                } label: {
                    Image(systemName: "plus")
                }
                .accessibilityLabel("Add")
            }
        }
        .sheet(isPresented: $subscribing) { SubscribeView() }
        .sheet(isPresented: $adding) { NavigationStack { AddView() } }
        .refreshable { await store.refresh() }
    }
}

struct ShowDetail: View {
    @EnvironmentObject var store: Store
    let showID: Int
    @State private var more: [Episode] = []     // back catalog loaded with "Show more"
    @State private var loadingMore = false
    @State private var limitMessage: String?

    var body: some View {
        let show = store.shows.first { $0.id == showID }
        List {
            if store.offline { OfflineNote() }
            if let show {
                Section {
                    if show.kind != "inbox" {
                        Toggle("Auto-download new episodes", isOn: Binding(
                            get: { show.auto_download ?? true },
                            set: { v in Task {
                                do { try await API.showSettings(show.id, autoDownload: v) }
                                catch { limitMessage = error.localizedDescription }
                                await store.refresh()
                            } }))
                    }
                    Picker("Episode order", selection: Binding(
                        get: { show.oldest_first ?? false },
                        set: { v in Task { try? await API.showSettings(show.id, oldestFirst: v); await store.refresh() } })) {
                        Text("Newest first").tag(false)
                        Text("Oldest first").tag(true)
                    }
                    if store.isOwner {
                        Toggle("Cut ads", isOn: Binding(
                            get: { show.cut_ads ?? true },
                            set: { v in Task { try? await API.showSettings(show.id, cutAds: v); await store.refresh() } }))
                    }
                    Picker("After I finish", selection: Binding(
                        get: { show.keep_days ?? 0 },
                        set: { v in Task { try? await API.showSettings(show.id, keepDays: v); await store.refresh() } })) {
                        Text("Remove right away").tag(0)
                        Text("Keep 1 day").tag(1)
                        Text("Keep 1 week").tag(7)
                        Text("Keep 30 days").tag(30)
                        Text("Keep until I delete").tag(-1)
                    }
                    Picker("If I don't play it", selection: Binding(
                        get: { show.unplayed_days ?? 30 },
                        set: { v in Task { try? await API.showSettings(show.id, unplayedDays: v); await store.refresh() } })) {
                        Text("Remove after 3 days").tag(3)
                        Text("Remove after 1 week").tag(7)
                        Text("Remove after 2 weeks").tag(14)
                        Text("Remove after 30 days").tag(30)
                        Text("Remove after 90 days").tag(90)
                        Text("Never remove").tag(-1)
                    }
                    if store.isOwner {
                        NavigationLink {
                            InstructionsView(show: show)
                        } label: {
                            LabeledContent("Instructions",
                                           value: (show.instructions ?? "").isEmpty ? "None" : show.instructions!)
                                .lineLimit(1)
                        }
                    }
                } footer: {
                    Text(((show.cut_ads ?? true)
                          ? (store.isOwner ? "Instructions tell the ad cutter what to keep or cut for this show. " : "")
                          : "New episodes of this show download as they are, with ads. ")
                         + ((show.auto_download ?? true) ? "" : "New episodes just appear under Not cut yet. ")
                         + "Every episode of the show is listed below; tap the button on one to get it. "
                         + "Swipe right on an episode and tap Keep to hold on to it.")
                }
                // 1. Cut and on this iPhone  2. Cut on the Mac, not downloaded  3. Not cut (yet)
                let ordered = (show.oldest_first ?? false) ? Array(show.episodes.reversed()) : show.episodes
                let onPhone = ordered.filter {
                    store.local.contains($0.id) && ($0.status == "done" || store.isKeptCopy($0))
                }
                let onMac = ordered.filter {
                    $0.status == "done" && !store.local.contains($0.id) && ($0.on_mac ?? true)
                }
                let working = ordered.filter {
                    ["new", "processing", "cancelling", "failed", "budget"].contains($0.status)
                }
                let uncut = notCut(show, ordered)
                // The library only carries the first page of a big back catalog.
                let catalogShown = uncut.filter { $0.status == "skipped" }.count
                let catalogLeft = max(0, (show.catalog_total ?? catalogShown) - catalogShown)
                if !working.isEmpty {
                    Section("Cutting on the server") {
                        ForEach(working) { ep in QueueRow(show: show, episode: ep) }
                    }
                }
                Section("On this iPhone (\(onPhone.count))") {
                    if onPhone.isEmpty {
                        Text("Nothing downloaded yet.").font(.footnote).foregroundStyle(.secondary)
                    }
                    ForEach(onPhone) { ep in EpisodeRow(show: show, episode: ep) }
                }
                if !onMac.isEmpty {
                    Section("Cut, on the server (\(onMac.count))") {
                        ForEach(onMac) { ep in
                            if store.progress[ep.id] != nil || (ep.phone_wanted ?? false) {
                                EpisodeRow(show: show, episode: ep)   // downloading now
                            } else {
                                CatalogRow(episode: ep, action: "Download", icon: "arrow.down.circle")
                            }
                        }
                    }
                }
                if !uncut.isEmpty || catalogLeft > 0 {
                    Section("Not cut yet (\(uncut.count + catalogLeft))") {
                        ForEach(uncut) { ep in
                            CatalogRow(episode: ep, action: "Cut & download", icon: "scissors.circle")
                        }
                        if catalogLeft > 0 && !store.offline {
                            Button {
                                loadMore(show, offset: catalogShown)
                            } label: {
                                HStack {
                                    Text("Show more (\(catalogLeft) left)")
                                    if loadingMore { Spacer(); ProgressView() }
                                }
                            }
                            .disabled(loadingMore)
                        }
                    }
                }
            }
        }
        .navigationTitle(show?.title ?? "")
        .alert(limitMessage ?? "", isPresented: Binding(get: { limitMessage != nil },
                                                        set: { if !$0 { limitMessage = nil } })) {
            Button("OK", role: .cancel) {}
        }
        .refreshable { await store.refresh() }
    }

    /// Not cut yet, or cut but no longer on the server: the library's ones, then any loaded
    /// with "Show more" that haven't since been cut.
    func notCut(_ show: Show, _ ordered: [Episode]) -> [Episode] {
        let fromLibrary = ordered.filter {
            $0.status == "skipped" || ($0.status == "done" && !($0.on_mac ?? true) && !store.local.contains($0.id))
        }
        let inLibrary = Set(show.episodes.map(\.id))
        return fromLibrary + more.filter { !inLibrary.contains($0.id) }
    }

    func loadMore(_ show: Show, offset: Int) {
        loadingMore = true
        Task {
            defer { loadingMore = false }
            guard let page = try? await API.catalog(show.id, offset: offset) else { return }
            let have = Set(more.map(\.id))
            more += page.episodes.filter { !have.contains($0.id) }
        }
    }
}

struct SubscribeView: View {
    @EnvironmentObject var store: Store
    @Environment(\.dismiss) var dismiss
    @State private var query = ""
    @State private var results: [SearchResult] = []
    @State private var message: String?
    @State private var busy = false

    var body: some View {
        NavigationStack {
            List {
                Section {
                    TextField("Search podcasts, or paste a feed, YouTube or Rumble channel link", text: $query)
                        .autocorrectionDisabled().textInputAutocapitalization(.never)
                        .submitLabel(.search)
                        .onSubmit(go)
                    if busy { ProgressView() }
                    if let message { Text(message).font(.footnote) }
                }
                ForEach(results) { r in
                    Button { subscribe(r.feed_url) } label: {
                        HStack(spacing: 12) {
                            Artwork(url: URL(string: r.image), size: 44)
                            VStack(alignment: .leading) {
                                Text(r.title).foregroundStyle(.primary)
                                Text(r.author).font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            }
            .scrollDismissesKeyboard(.immediately)
            .navigationTitle("Subscribe")
            .toolbar { Button("Done") { dismiss() } }
        }
    }

    func go() {
        let q = query.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty else { return }
        if q.hasPrefix("http") { subscribe(q); return }
        busy = true
        Task {
            results = (try? await API.search(q)) ?? []
            message = results.isEmpty ? "No podcasts found" : nil
            busy = false
        }
    }

    func subscribe(_ link: String) {
        busy = true
        Task {
            do {
                try await API.subscribe(link)
                await store.refresh()
                dismiss()
            } catch {
                message = error.localizedDescription
            }
            busy = false
        }
    }
}

// MARK: - Add a one-off

struct AddView: View {
    @EnvironmentObject var store: Store
    @Environment(\.dismiss) var dismiss
    @State private var link = ""
    @State private var cut = true
    @State private var instructions = ""
    @State private var message: String?
    @State private var busy = false
    @FocusState private var editing: Bool
    @FocusState private var editingInstructions: Bool

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text("Paste a YouTube, Rumble or podcast episode link.")
                    .foregroundStyle(.secondary)
                HStack {
                    TextField("https://...", text: $link)
                        .autocorrectionDisabled().textInputAutocapitalization(.never)
                        .keyboardType(.URL)
                        .submitLabel(.go)
                        .focused($editing)
                        .onSubmit { if !link.isEmpty { add() } }
                        .padding(12)
                        .background(.quaternary.opacity(0.6), in: RoundedRectangle(cornerRadius: 10))
                    Button {
                        link = UIPasteboard.general.string ?? ""
                        editing = false
                    } label: {
                        Image(systemName: "doc.on.clipboard").font(.title3)
                    }
                    .buttonStyle(.bordered)
                    .accessibilityLabel("Paste")
                }
                Toggle("Cut ads", isOn: $cut)
                if cut && store.isOwner {
                    TextField("Instructions for this one (optional), e.g. \"keep ads for Brand X\"",
                              text: $instructions, axis: .vertical)
                        .lineLimit(2...5)
                        .focused($editingInstructions)
                        .padding(12)
                        .background(.quaternary.opacity(0.6), in: RoundedRectangle(cornerRadius: 10))
                }
                Button {
                    add()
                } label: {
                    HStack {
                        if busy { ProgressView().tint(.white) }
                        Text("Add to MonoListen").bold()
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 6)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(link.isEmpty || busy)
                if let message { Text(message).font(.callout) }
                Text("Single episodes go into One-offs. You can also use the Share button in YouTube, Rumble or Apple Podcasts and pick MonoListen. Episodes download to your phone on Wi-Fi only.")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            .padding()
            .frame(maxWidth: .infinity, minHeight: 650, alignment: .top)
            .contentShape(Rectangle())
            .onTapGesture { editing = false; editingInstructions = false }   // tap outside to hide the keyboard
        }
        .scrollDismissesKeyboard(.interactively)
        .toolbar {
            ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
            ToolbarItemGroup(placement: .keyboard) {
                Spacer()
                Button("Done") { editing = false; editingInstructions = false }
            }
        }
        .navigationTitle("Add an Episode")
        .navigationBarTitleDisplayMode(.inline)
    }

    func add() {
        editing = false
        editingInstructions = false
        busy = true
        Task {
            do {
                message = try await API.add(link, cut: cut, instructions: cut ? instructions : "")
                link = ""
                instructions = ""
                await store.refresh()
            } catch {
                message = error.localizedDescription
            }
            busy = false
        }
    }
}

// MARK: - Instructions for the ad cutter

/// One show's instructions for the ad cutter.
struct InstructionsView: View {
    @EnvironmentObject var store: Store
    @Environment(\.dismiss) var dismiss
    let show: Show
    @State private var text = ""
    @State private var saving = false
    @FocusState private var focused: Bool

    var body: some View {
        Form {
            Section {
                TextEditor(text: $text).frame(minHeight: 160).focused($focused)
            } header: {
                Text("For \(show.title)")
            } footer: {
                Text("Which ads to keep or cut, in plain English. Examples: \"Keep ads for Brand X.\" \"Keep the host's own Patreon plugs.\" Only ads are ever cut. Applies to new episodes; swipe right on an episode and tap Re-cut to apply it to one you already have.")
            }
            Button {
                saving = true
                Task {
                    try? await API.showSettings(show.id, instructions: text)
                    await store.refresh()
                    saving = false
                    dismiss()
                }
            } label: {
                Text(saving ? "Saving..." : "Save").bold().frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .listRowBackground(Color.clear)
        }
        .scrollDismissesKeyboard(.interactively)
        .toolbar {
            ToolbarItemGroup(placement: .keyboard) {
                Spacer()
                Button("Done") { focused = false }
            }
        }
        .navigationTitle("Ad instructions")
        .onAppear { text = show.instructions ?? "" }
    }
}

// MARK: - Sign in

struct SignInView: View {
    @EnvironmentObject var store: Store
    @State private var key = ""
    @State private var busy = false
    @State private var message: String?
    @FocusState private var focused: Bool

    var body: some View {
        VStack(spacing: 20) {
            Spacer()
            Text("MonoListen").font(.largeTitle.bold())
            TextField("Login key", text: $key)
                .autocorrectionDisabled().textInputAutocapitalization(.never)
                .textContentType(.password)
                .submitLabel(.go)
                .focused($focused)
                .onSubmit(signIn)
                .padding(12)
                .background(.quaternary.opacity(0.6), in: RoundedRectangle(cornerRadius: 10))
            Button(action: signIn) {
                HStack {
                    if busy { ProgressView().tint(.white) }
                    Text("Sign In").bold()
                }
                .frame(maxWidth: .infinity).padding(.vertical, 6)
            }
            .buttonStyle(.borderedProminent).controlSize(.large)
            .disabled(key.trimmingCharacters(in: .whitespaces).isEmpty || busy)
            if let message { Text(message).font(.callout).foregroundStyle(.red) }
            Spacer(); Spacer()
        }
        .padding(24)
        .onAppear { focused = true }
    }

    func signIn() {
        busy = true
        message = nil
        Task {
            do {
                _ = try await API.signIn(key)
                await store.didSignIn()
            } catch {
                message = API.isRejection(error) ? error.localizedDescription
                    : "Can't reach the MonoListen server. (\(error.localizedDescription))"
            }
            busy = false
        }
    }
}

// MARK: - Settings

struct SettingsView: View {
    @EnvironmentObject var store: Store
    @State private var budget: Double = 2
    @State private var action = "wait"
    @State private var macDays = 14
    @State private var loaded = false
    @State private var reporting = false
    @State private var sendingFeedback = false
    @State private var confirmSignOut = false
    @AppStorage("skipForward") private var skipFwd: Double = 30
    @AppStorage("skipBack") private var skipBack: Double = 15
    @AppStorage("newEpisodesOnTop") private var newOnTop = true
    @EnvironmentObject var player: Player

    var body: some View {
        Form {
            if let s = store.settings {
                Section {
                    if store.isOwner {
                        Stepper(value: $budget, in: 0...50, step: 0.5) {
                            LabeledContent("Monthly budget", value: dollars(budget))
                        }
                    } else {
                        LabeledContent("Monthly budget", value: dollars(s.monthly_budget))
                    }
                    LabeledContent("Used this month", value: dollars(s.spent_this_month))
                    LabeledContent("Used in total", value: dollars(s.spent_total))
                    if store.isOwner {
                        Picker("When it runs out", selection: $action) {
                            Text("Wait for next month").tag("wait")
                            Text("Download with ads").tag("uncut")
                        }
                    }
                    if s.waiting_for_budget > 0 {
                        Text("\(s.waiting_for_budget) episode(s) waiting for your limit to reset.")
                            .font(.footnote).foregroundStyle(.orange)
                    }
                } header: {
                    Text("Claude ad detection")
                } footer: {
                    if store.isOwner {
                        Text("Each episode costs well under a cent with Haiku. For a hard limit too, set a monthly spend limit at console.anthropic.com under Settings, then Limits.")
                    }
                }
                if store.isOwner {
                Section {
                    Picker("Keep audio on the PC", selection: $macDays) {
                        Text("1 day after the phone is done").tag(1)
                        Text("1 week after").tag(7)
                        Text("2 weeks after").tag(14)
                        Text("30 days after").tag(30)
                    }
                    LabeledContent("Using on the PC", value: bytes(s.mac_storage_bytes))
                } header: {
                    Text("PC storage")
                } footer: {
                    Text("Transcripts are kept, so bringing an episode back later costs nothing extra unless you changed its instructions.")
                }
                }
                Section("Account") {
                    LabeledContent("Signed in as", value: s.user_name ?? "")
                    if let max = s.max_shows {
                        LabeledContent("Auto-download shows", value: "\(s.auto_shows ?? 0) of \(max)")
                    }
                    if let max = s.max_daily {
                        LabeledContent("Episodes today", value: "\(s.today ?? 0) of \(max)")
                    }
                    Button("Sign Out", role: .destructive) { confirmSignOut = true }
                }
            } else {
                Text("Can't reach the MonoListen server.")
            }
            Section {
                Picker("Skip forward", selection: $skipFwd) {
                    ForEach([10, 15, 30, 45, 60], id: \.self) { Text("\($0) seconds").tag(Double($0)) }
                }
                Picker("Skip back", selection: $skipBack) {
                    ForEach([5, 10, 15, 30], id: \.self) { Text("\($0) seconds").tag(Double($0)) }
                }
                Picker("New episodes in Up Next", selection: $newOnTop) {
                    Text("Add to top").tag(true)
                    Text("Add to bottom").tag(false)
                }
            } header: {
                Text("Playback")
            } footer: {
                Text("Also used by the lock screen, headphones and your car's forward and back buttons.")
            }
            Section {
                Button { sendingFeedback = true } label: { Label("Send feedback", systemImage: "bubble.left") }
                Button { reporting = true } label: { Label("Report a problem", systemImage: "flag") }
                Link(destination: URL(string: "https://venmo.com/u/zmarra")!) {
                    Label("Tip the developer", systemImage: "heart")
                }
            } footer: {
                Text(versionText).frame(maxWidth: .infinity).padding(.top, 12)
            }
        }
        .sheet(isPresented: $reporting) { ReportView(episode: nil, position: nil) }
        .sheet(isPresented: $sendingFeedback) { FeedbackView() }
        .confirmationDialog("Sign out? Downloaded episodes are removed from this device.",
                            isPresented: $confirmSignOut, titleVisibility: .visible) {
            Button("Sign Out", role: .destructive) { store.signOut() }
        }
        .navigationTitle("Settings")
        .onAppear { load() }
        .onChange(of: store.settings) { _, _ in load() }
        .onChange(of: budget) { _, v in save(["monthly_budget": v]) }
        .onChange(of: action) { _, v in save(["budget_action": v]) }
        .onChange(of: skipFwd) { _, _ in player.refreshSkipIntervals() }
        .onChange(of: skipBack) { _, _ in player.refreshSkipIntervals() }
        .onChange(of: macDays) { _, v in save(["mac_keep_days": v]) }
    }

    var versionText: String {
        let v = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "?"
        let b = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "?"
        let server = store.settings?.server_version.map { " · server \($0)" } ?? ""
        return "MonoListen \(v) (\(b)) pre-alpha\(server)"
    }

    func load() {
        guard !loaded, let s = store.settings else { return }
        budget = s.monthly_budget
        action = s.budget_action
        macDays = s.mac_keep_days
        loaded = true
    }

    func save(_ body: [String: Any]) {
        guard loaded else { return }
        Task {
            try? await API.saveSettings(body)
            await store.refresh()
        }
    }
}

func dollars(_ d: Double) -> String { String(format: d < 1 && d > 0 ? "$%.3f" : "$%.2f", d) }

// MARK: - Player

struct MiniPlayer: View {
    @EnvironmentObject var player: Player

    var body: some View {
        if let ep = player.current {
            HStack(spacing: 12) {
                Artwork(url: ep.imageURL, size: 40)
                Text(ep.title).font(.footnote.weight(.semibold)).lineLimit(1)
                Spacer()
                Button { player.toggle() } label: {
                    Image(systemName: player.isPlaying ? "pause.fill" : "play.fill").font(.title3)
                }
                Button { player.skip(Player.skipForward) } label: {
                    Image(systemName: skipIcon("goforward", Player.skipForward)).font(.title3)
                }
            }
            .padding(10)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 14))
            .padding(.horizontal, 8)
        }
    }
}

struct PlayerView: View {
    @EnvironmentObject var player: Player
    @EnvironmentObject var store: Store
    @State private var scrub: Double?
    @State private var reporting = false
    @State private var speedSheet = false

    var body: some View {
        if let ep = player.current {
            VStack(spacing: 24) {
                Artwork(url: ep.imageURL, size: 260).padding(.top, 32)
                VStack(spacing: 6) {
                    Text(store.show(of: ep)?.title ?? "").font(.caption).foregroundStyle(.secondary)
                    Text(ep.title).font(.headline).multilineTextAlignment(.center)
                }
                .padding(.horizontal)
                VStack {
                    Slider(value: Binding(get: { scrub ?? player.position },
                                          set: { scrub = $0 }),
                           in: 0...max(player.duration, 1)) { editing in
                        if !editing, let s = scrub { player.seek(to: s); scrub = nil }
                    }
                    HStack {
                        Text(clock(scrub ?? player.position))
                        Spacer()
                        Text("-" + clock(max(player.duration - (scrub ?? player.position), 0)))
                    }
                    .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                }
                .padding(.horizontal, 24)
                HStack(spacing: 44) {
                    Button { player.skip(-Player.skipBack) } label: {
                        Image(systemName: skipIcon("gobackward", Player.skipBack))
                    }
                    Button { player.toggle() } label: {
                        Image(systemName: player.isPlaying ? "pause.circle.fill" : "play.circle.fill")
                            .font(.system(size: 64))
                    }
                    Button { player.skip(Player.skipForward) } label: {
                        Image(systemName: skipIcon("goforward", Player.skipForward))
                    }
                }
                .font(.title)
                Button { speedSheet = true } label: {
                    Text(speedLabel(player.rate)).font(.headline.monospacedDigit())
                        .contentTransition(.numericText(value: Double(player.rate)))
                        .padding(.horizontal, 16).padding(.vertical, 7)
                        .background(.quaternary, in: Capsule())
                }
                .buttonStyle(.plain)
                Button { reporting = true } label: {
                    Label("Report a problem", systemImage: "flag")
                }
                .font(.footnote)
                .foregroundStyle(.secondary)
                Spacer()
            }
            .sheet(isPresented: $reporting) { ReportView(episode: ep, position: player.position) }
            .sheet(isPresented: $speedSheet) {
                SpeedSheet(showTitle: store.show(of: ep)?.title ?? "this show")
                    .presentationDetents([.height(360)])
                    .presentationDragIndicator(.visible)
            }
        }
    }
}

// MARK: - Speed

struct SpeedSheet: View {
    @EnvironmentObject var player: Player
    @EnvironmentObject var store: Store
    let showTitle: String
    @State private var forShow = true
    @State private var value: Double = 1

    private let presets: [Double] = [1.0, 1.2, 1.5, 1.8, 2.0]

    var body: some View {
        VStack(spacing: 20) {
            Text(speedLabel(Float(value)))
                .font(.system(size: 48, weight: .semibold, design: .rounded).monospacedDigit())
                .contentTransition(.numericText(value: value))
                .animation(.snappy(duration: 0.2), value: value)
                .padding(.top, 24)
            HStack(spacing: 16) {
                stepButton("minus", -0.1)
                Slider(value: $value, in: 0.5...3.0, step: 0.05)
                stepButton("plus", 0.1)
            }
            .padding(.horizontal)
            HStack(spacing: 8) {
                ForEach(presets, id: \.self) { p in
                    Button { set(p) } label: {
                        Text(speedLabel(Float(p))).font(.subheadline.weight(.medium).monospacedDigit())
                            .frame(maxWidth: .infinity).padding(.vertical, 8)
                            .background(abs(value - p) < 0.001 ? AnyShapeStyle(.tint) : AnyShapeStyle(.quaternary),
                                        in: Capsule())
                            .foregroundStyle(abs(value - p) < 0.001 ? .white : .primary)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal)
            Picker("Apply to", selection: $forShow) {
                Text("Just \(showTitle)").tag(true)
                Text("All shows").tag(false)
            }
            .pickerStyle(.segmented)
            .padding(.horizontal)
            Spacer()
        }
        .sensoryFeedback(.selection, trigger: value)
        .onAppear {
            value = Double(player.rate)
            forShow = player.current.flatMap { store.show(of: $0) }.flatMap { player.showRate($0.id) } != nil
        }
        .onChange(of: value) { _, v in player.setRate(Float(v), forShow: forShow) }
        .onChange(of: forShow) { _, v in
            if v { player.setRate(Float(value), forShow: true) } else {
                player.clearShowRate()
                player.setRate(Float(value), forShow: false)
            }
        }
    }

    func set(_ v: Double) {
        withAnimation(.snappy(duration: 0.2)) { value = min(3.0, max(0.5, (v * 20).rounded() / 20)) }
    }

    func stepButton(_ icon: String, _ delta: Double) -> some View {
        Button { set(value + delta) } label: {
            Image(systemName: icon).font(.headline).frame(width: 40, height: 40)
                .background(.quaternary, in: Circle())
        }
        .buttonStyle(.plain)
        .buttonRepeatBehavior(.enabled)
    }
}

/// SF Symbol for a skip button, e.g. goforward.30 (falls back to the plain arrow).
func skipIcon(_ base: String, _ seconds: Double) -> String {
    [5, 10, 15, 30, 45, 60, 75, 90].contains(Int(seconds)) ? "\(base).\(Int(seconds))" : base
}

func speedLabel(_ r: Float) -> String {
    let s = String(format: "%.2f", r)
    let trimmed = s.hasSuffix("0") ? String(s.dropLast()) : s
    return (trimmed.hasSuffix(".0") ? String(trimmed.dropLast(2)) : trimmed) + "x"
}

// MARK: - Helpers

struct Artwork: View {
    let url: URL?
    let size: CGFloat

    var body: some View {
        AsyncImage(url: url) { img in
            img.resizable().scaledToFill()
        } placeholder: {
            Rectangle().fill(.quaternary).overlay(Image(systemName: "waveform").foregroundStyle(.secondary))
        }
        .frame(width: size, height: size)
        .clipShape(RoundedRectangle(cornerRadius: size / 8))
    }
}

private let rssDate: DateFormatter = {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.dateFormat = "EEE, dd MMM yyyy HH:mm:ss Z"
    return f
}()

/// "Nov 23" (or "Nov 23, 2024" for other years) from an RSS or YouTube date.
func shortDate(_ s: String?) -> String {
    guard let s, !s.isEmpty else { return "" }
    var date = rssDate.date(from: s)
    if date == nil, s.count == 8, let d = Int(s) {  // YouTube: YYYYMMDD
        date = Calendar.current.date(from: DateComponents(year: d / 10000, month: d / 100 % 100, day: d % 100))
    }
    guard let date else { return String(s.prefix(16)) }
    let sameYear = Calendar.current.isDate(date, equalTo: Date(), toGranularity: .year)
    return sameYear ? date.formatted(.dateTime.month(.abbreviated).day())
                    : date.formatted(.dateTime.month(.abbreviated).day().year())
}

func bytes(_ n: Int64) -> String {
    ByteCountFormatter.string(fromByteCount: n, countStyle: .file)
}

func minutes(_ seconds: Double?) -> String {
    guard let s = seconds, s > 0 else { return "" }
    let m = Int(s / 60)
    return m >= 60 ? "\(m / 60) h \(m % 60) min" : "\(m) min"
}

func clock(_ s: Double) -> String {
    guard s.isFinite else { return "0:00" }
    let t = Int(s)
    return t >= 3600 ? String(format: "%d:%02d:%02d", t / 3600, t / 60 % 60, t % 60)
                     : String(format: "%d:%02d", t / 60, t % 60)
}
