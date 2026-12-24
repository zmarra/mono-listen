import Foundation

struct Library: Codable {
    let shows: [Show]
    let network: NetworkState?
    let settings: AppSettings?
}

struct AppSettings: Codable, Equatable {
    var monthly_budget: Double
    var budget_action: String
    var mac_keep_days: Int
    let spent_this_month: Double
    let spent_total: Double
    let waiting_for_budget: Int
    let mac_storage_bytes: Int64
    let server_version: String?
    let user_name: String?
    let is_admin: Bool?
    let max_shows: Int?      // shows with auto-download on (nil = no limit)
    let shows: Int?
    let auto_shows: Int?
    let max_daily: Int?      // episodes processed per day (nil = no limit)
    let today: Int?
}

struct NetworkState: Codable { let ok: Bool; let reason: String }

struct Show: Codable, Identifiable, Hashable {
    let id: Int
    let kind: String
    let title: String
    let image: String
    let instructions: String?
    let cut_ads: Bool?
    let keep_days: Int?
    let unplayed_days: Int?
    let auto_download: Bool?
    let oldest_first: Bool?
    /// Back-catalog (not cut yet) episodes in all; the library only carries the first page.
    let catalog_total: Int?
    var episodes: [Episode]
}

struct Episode: Codable, Identifiable, Hashable {
    let id: Int
    let title: String
    let description: String
    let published: String?
    let status: String
    let error: String?
    let image: String
    let media_url: String?
    let duration: Double?
    let size: Int?
    let removed_seconds: Double?
    var keep: Bool      // var: changed on the phone right away, even offline
    var played: Bool
    let processed_at: String?
    let phone_wanted: Bool?
    let phone_keep: Bool?   // a copy already on this phone should stay (nil: older server)
    let on_mac: Bool?

    var imageURL: URL? { URL(string: image) }
    var mediaURL: URL? { media_url.flatMap(URL.init(string:)) }
    var adMinutes: Double { (removed_seconds ?? 0) / 60 }
}

enum API {
    /// The server address, then the listener's login key, then the path.
    static func url(_ path: String, key: String? = nil) -> URL {
        Config.server.appendingPathComponent(key ?? Account.key ?? "signed-out").appendingPathComponent(path)
    }

    struct Me: Decodable { let name: String; let is_admin: Bool }

    /// Check a login key. Throws with a readable message when it's wrong.
    static func signIn(_ key: String) async throws -> Me {
        let k = key.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !k.isEmpty, !k.contains("/") else { throw NSError(domain: "MonoListen", code: 404,
            userInfo: [NSLocalizedDescriptionKey: "That key didn't work."]) }
        let (data, resp) = try await session.data(from: url("api/me", key: k))
        switch (resp as? HTTPURLResponse)?.statusCode {
        case 200: break
        case 429: throw NSError(domain: "MonoListen", code: 429,
            userInfo: [NSLocalizedDescriptionKey: "Too many tries. Wait a minute."])
        default: throw NSError(domain: "MonoListen", code: 404,
            userInfo: [NSLocalizedDescriptionKey: "That key didn't work."])
        }
        let me = try JSONDecoder().decode(Me.self, from: data)
        Account.save(k)
        return me
    }

    /// Gives up quickly when the server doesn't answer at all (offline, Tailscale off),
    /// but lets a slow transfer over a relayed connection finish. Responses are gzipped.
    static let session: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 30     // no data for this long: unreachable
        cfg.timeoutIntervalForResource = 180   // whole response, however slow the link
        cfg.waitsForConnectivity = false
        return URLSession(configuration: cfg)
    }()

    /// The raw library JSON, so the app can save it and show it offline.
    static func libraryData() async throws -> Data {
        let (data, resp) = try await session.data(from: url("api/library"))
        try check(resp, data)
        return data
    }

    struct CatalogPage: Decodable { let episodes: [Episode]; let total: Int }

    /// More of a show's back catalog (the library only includes the first page).
    static func catalog(_ showID: Int, offset: Int, limit: Int = 100) async throws -> CatalogPage {
        var comps = URLComponents(url: url("api/shows/\(showID)/catalog"), resolvingAgainstBaseURL: false)!
        comps.queryItems = [URLQueryItem(name: "offset", value: String(offset)),
                            URLQueryItem(name: "limit", value: String(limit))]
        let (data, resp) = try await session.data(from: comps.url!)
        try check(resp, data)
        return try JSONDecoder().decode(CatalogPage.self, from: data)
    }

    /// True when the server answered and refused (e.g. the episode is gone), as opposed to
    /// not being reachable. Refused actions aren't worth retrying later.
    static func isRejection(_ error: Error) -> Bool {
        let e = error as NSError
        return e.domain == "MonoListen" && (400..<500).contains(e.code)
    }

    static func episode(_ id: Int, _ action: String) async throws {
        try await post("api/episodes/\(id)/\(action)", body: nil)
    }

    static func subscribe(_ link: String) async throws {
        try await post("api/subscribe", body: ["url": link])
    }

    static func saveSettings(_ body: [String: Any]) async throws {
        try await post("api/settings", body: body)
    }

    struct EpisodeDetail: Decodable { let id: Int; let title: String; let description: String; let published: String? }

    static func episodeDetail(_ id: Int) async throws -> EpisodeDetail {
        let (data, resp) = try await session.data(from: url("api/episodes/\(id)"))
        try check(resp, data)
        return try JSONDecoder().decode(EpisodeDetail.self, from: data)
    }

    static func report(_ text: String, episodeID: Int?, position: Double?) async throws {
        var body: [String: Any] = ["text": text, "app_version": appVersion]
        if let episodeID { body["episode_id"] = episodeID }
        if let position { body["position"] = position }
        try await post("api/report", body: body)
    }

    static func feedback(_ text: String) async throws {
        try await post("api/feedback", body: ["text": text, "app_version": appVersion])
    }

    /// "1.0 (101)": marketing version and build number.
    static var appVersion: String {
        let v = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "?"
        let b = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "?"
        return "\(v) (\(b))"
    }

    static func unsubscribe(_ showID: Int) async throws {
        try await post("api/shows/\(showID)/unsubscribe", body: nil)
    }

    /// Queue a one-off episode or video. Returns the server's message.
    @discardableResult
    static func add(_ link: String, cut: Bool = true, instructions: String = "") async throws -> String {
        try await post("add", body: ["url": link, "cut": cut, "instructions": instructions])
    }

    static func showSettings(_ showID: Int, instructions: String? = nil, cutAds: Bool? = nil,
                             keepDays: Int? = nil, unplayedDays: Int? = nil,
                             autoDownload: Bool? = nil, oldestFirst: Bool? = nil) async throws {
        var body: [String: Any] = [:]
        if let instructions { body["instructions"] = instructions }
        if let cutAds { body["cut_ads"] = cutAds }
        if let keepDays { body["keep_days"] = keepDays }
        if let unplayedDays { body["unplayed_days"] = unplayedDays }
        if let autoDownload { body["auto_download"] = autoDownload }
        if let oldestFirst { body["oldest_first"] = oldestFirst }
        try await post("api/shows/\(showID)/settings", body: body)
    }

    @discardableResult
    static func post(_ path: String, body: [String: Any]?) async throws -> String {
        var req = URLRequest(url: url(path))
        req.httpMethod = "POST"
        req.timeoutInterval = 120
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let (data, resp) = try await session.data(for: req)
        try check(resp, data)
        return String(decoding: data, as: UTF8.self)
    }

    static func check(_ resp: URLResponse, _ data: Data) throws {
        guard let http = resp as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            // FastAPI errors come as {"detail": "..."}; show just the message.
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"] as? String
            let msg = detail ?? String(decoding: data, as: UTF8.self)
            throw NSError(domain: "MonoListen", code: (resp as? HTTPURLResponse)?.statusCode ?? 0,
                          userInfo: [NSLocalizedDescriptionKey: msg.isEmpty ? "Server error" : msg])
        }
    }
}

struct SearchResult: Decodable, Identifiable, Hashable {
    let title: String
    let author: String
    let feed_url: String
    let image: String
    var id: String { feed_url }
}

extension API {
    static func search(_ term: String) async throws -> [SearchResult] {
        var comps = URLComponents(url: url("search"), resolvingAgainstBaseURL: false)!
        comps.queryItems = [URLQueryItem(name: "q", value: term)]
        let (data, resp) = try await session.data(from: comps.url!)
        try check(resp, data)
        return try JSONDecoder().decode([SearchResult].self, from: data)
    }
}
