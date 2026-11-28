import SwiftUI

struct RootView: View {
    @EnvironmentObject var store: Store
    @EnvironmentObject var player: Player
    @State private var showPlayer = false

    var body: some View {
        TabView {
            NavigationStack { UpNextView() }
                .tabItem { Label("Up Next", systemImage: "list.bullet") }
            NavigationStack { ShowsView() }
                .tabItem { Label("Shows", systemImage: "square.stack") }
            NavigationStack { AddView() }
                .tabItem { Label("Add", systemImage: "plus.circle") }
        }
        .safeAreaInset(edge: .bottom) {
            if player.current != nil {
                MiniPlayer().onTapGesture { showPlayer = true }
                    .padding(.bottom, 52)
            }
        }
        .sheet(isPresented: $showPlayer) { PlayerView() }
    }
}

// MARK: - Up Next

struct UpNextView: View {
    @EnvironmentObject var store: Store

    var body: some View {
        List {
            if let err = store.error {
                Text(err).font(.footnote).foregroundStyle(.red)
            }
            if let why = store.macPaused {
                Label("Mac paused: \(why). It resumes on regular Wi-Fi.", systemImage: "wifi.exclamationmark")
                    .font(.footnote).foregroundStyle(.orange)
            }
            if store.upNext.isEmpty && store.error == nil {
                Text(store.loading ? "Loading..." : "Nothing new. New episodes appear here once your Mac has cut the ads.")
                    .foregroundStyle(.secondary)
            }
            ForEach(store.upNext, id: \.episode.id) { item in
                EpisodeRow(show: item.show, episode: item.episode)
            }
            if !store.local.isEmpty {
                Section {
                    LabeledContent("Downloaded on this iPhone",
                                   value: "\(store.local.count) episodes, \(bytes(store.localBytes))")
                        .font(.footnote)
                }
            }
            if !store.inProgress.isEmpty {
                Section("On your Mac") {
                    ForEach(store.inProgress, id: \.episode.id) { item in
                        QueueRow(show: item.show, episode: item.episode)
                    }
                }
            }
        }
        .navigationTitle("Up Next")
        .refreshable { await store.refresh() }
    }
}

struct EpisodeRow: View {
    @EnvironmentObject var store: Store
    @EnvironmentObject var player: Player
    let show: Show
    let episode: Episode

    var body: some View {
        Button {
            player.play(episode)
        } label: {
            HStack(alignment: .top, spacing: 12) {
                Artwork(url: episode.imageURL ?? URL(string: show.image), size: 56)
                VStack(alignment: .leading, spacing: 4) {
                    Text(show.title).font(.caption).foregroundStyle(.secondary)
                    Text(episode.title).font(.subheadline.weight(.semibold)).lineLimit(3)
                    HStack(spacing: 8) {
                        Text(minutes(episode.duration))
                        if let size = episode.size { Text(bytes(Int64(size))) }
                        if episode.adMinutes > 0.05 {
                            Text("\(String(format: "%.1f", episode.adMinutes)) min of ads cut")
                        }
                        if episode.keep { Image(systemName: "pin.fill") }
                        if episode.played { Text("Played") }
                    }
                    .font(.caption).foregroundStyle(.secondary)
                    downloadState
                }
                Spacer(minLength: 0)
                if player.current?.id == episode.id {
                    Image(systemName: player.isPlaying ? "speaker.wave.2.fill" : "pause.fill")
                        .foregroundStyle(.tint)
                }
            }
        }
        .buttonStyle(.plain)
        .swipeActions(edge: .trailing) {
            Button("Played") { Task { await store.markPlayed(episode) } }.tint(.green)
        }
        .swipeActions(edge: .leading) {
            Button(episode.keep ? "Unkeep" : "Keep") { Task { await store.toggleKeep(episode) } }
                .tint(.orange)
            Button("Re-cut") { Task { await store.recut(episode) } }.tint(.blue)
        }
    }

    @ViewBuilder var downloadState: some View {
        if let p = store.progress[episode.id] {
            ProgressView(value: p).frame(maxWidth: 160)
        } else if !store.local.contains(episode.id) && !episode.played {
            Text("Not downloaded yet (downloads on Wi-Fi)").font(.caption2).foregroundStyle(.orange)
        }
    }
}

struct QueueRow: View {
    @EnvironmentObject var store: Store
    let show: Show
    let episode: Episode

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(show.title).font(.caption).foregroundStyle(.secondary)
            Text(episode.title).font(.subheadline).lineLimit(2)
            switch episode.status {
            case "processing": Label("Cutting ads now", systemImage: "scissors").font(.caption)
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
        .toolbar { Button { subscribing = true } label: { Image(systemName: "plus") } }
        .sheet(isPresented: $subscribing) { SubscribeView() }
        .refreshable { await store.refresh() }
    }
}

struct ShowDetail: View {
    @EnvironmentObject var store: Store
    let showID: Int

    var body: some View {
        let show = store.shows.first { $0.id == showID }
        List {
            if let show {
                Section {
                    Toggle("Cut ads", isOn: Binding(
                        get: { show.cut_ads ?? true },
                        set: { v in Task { try? await API.showSettings(show.id, cutAds: v); await store.refresh() } }))
                    Picker("Keep downloads", selection: Binding(
                        get: { show.keep_days ?? 0 },
                        set: { v in Task { try? await API.showSettings(show.id, keepDays: v); await store.refresh() } })) {
                        Text("Until I finish it").tag(0)
                        Text("1 day after I finish").tag(1)
                        Text("1 week after I finish").tag(7)
                        Text("30 days after I finish").tag(30)
                        Text("Until I delete it").tag(-1)
                    }
                    NavigationLink {
                        InstructionsView(show: show)
                    } label: {
                        LabeledContent("Instructions",
                                       value: (show.instructions ?? "").isEmpty ? "None" : show.instructions!)
                            .lineLimit(1)
                    }
                } footer: {
                    Text(((show.cut_ads ?? true)
                          ? "Instructions tell the ad cutter what to keep or cut for this show. "
                          : "New episodes of this show download as they are, with ads. ")
                         + ((show.keep_days ?? 0) < 0 ? "" : "Unplayed episodes are removed after 30 days. ")
                         + "Swipe right on an episode and tap Keep to hold on to it.")
                }
                ForEach(show.episodes) { ep in
                    if ep.status == "done" {
                        EpisodeRow(show: show, episode: ep)
                    } else if ep.status != "done" {
                        QueueRow(show: show, episode: ep)
                    }
                }
            }
        }
        .navigationTitle(show?.title ?? "")
        .refreshable { await store.refresh() }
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
                if cut {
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
                        Text("Add to Mono-Listen").bold()
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 6)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(link.isEmpty || busy)
                if let message { Text(message).font(.callout) }
                Text("Single episodes go into \"Mono-Listen One-offs\". You can also use the Share button in YouTube, Rumble or Apple Podcasts and pick Mono-Listen. Episodes download to your phone on Wi-Fi only.")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            .padding()
            .frame(maxWidth: .infinity, minHeight: 650, alignment: .top)
            .contentShape(Rectangle())
            .onTapGesture { editing = false; editingInstructions = false }   // tap outside to hide the keyboard
        }
        .scrollDismissesKeyboard(.interactively)
        .toolbar {
            ToolbarItemGroup(placement: .keyboard) {
                Spacer()
                Button("Done") { editing = false; editingInstructions = false }
            }
        }
        .navigationTitle("Add")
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
                Text("Plain English. Examples: \"Keep ads for Brand X.\" \"Keep the host's own Patreon plugs.\" \"Also cut the listener mail segment.\" Applies to new episodes; swipe right on an episode and tap Re-cut to apply it to one you already have.")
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
                Button { player.skip(30) } label: { Image(systemName: "goforward.30").font(.title3) }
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
                    Button { player.skip(-15) } label: { Image(systemName: "gobackward.15") }
                    Button { player.toggle() } label: {
                        Image(systemName: player.isPlaying ? "pause.circle.fill" : "play.circle.fill")
                            .font(.system(size: 64))
                    }
                    Button { player.skip(30) } label: { Image(systemName: "goforward.30") }
                }
                .font(.title)
                Menu {
                    ForEach([1.0, 1.25, 1.5, 1.75, 2.0, 2.5], id: \.self) { r in
                        Button("\(r, specifier: "%g")x") { player.setRate(Float(r)) }
                    }
                } label: {
                    Text("\(Double(player.rate), specifier: "%g")x").font(.headline)
                        .padding(.horizontal, 14).padding(.vertical, 6)
                        .background(.quaternary, in: Capsule())
                }
                Spacer()
            }
        }
    }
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
