import Foundation

struct Library: Decodable {
    let shows: [Show]
    let network: NetworkState?
    let settings: AppSettings?
}

struct AppSettings: Decodable, Equatable {
    var monthly_budget: Double
    var budget_action: String
    var mac_keep_days: Int
    let spent_this_month: Double
    let spent_total: Double
    let waiting_for_budget: Int
    let mac_storage_bytes: Int64
    let server_version: String?
}

struct NetworkState: Decodable { let ok: Bool; let reason: String }

struct Show: Decodable, Identifiable, Hashable {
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
    let episodes: [Episode]
}

struct Episode: Decodable, Identifiable, Hashable {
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
    let keep: Bool
    let played: Bool
    let processed_at: String?
    let phone_wanted: Bool?
    let on_mac: Bool?

    var imageURL: URL? { URL(string: image) }
    var mediaURL: URL? { media_url.flatMap(URL.init(string:)) }
    var adMinutes: Double { (removed_seconds ?? 0) / 60 }
}

enum API {
    static func url(_ path: String) -> URL { Config.serverBase.appendingPathComponent(path) }

    static func library() async throws -> Library {
        let (data, resp) = try await URLSession.shared.data(from: url("api/library"))
        try check(resp, data)
        return try JSONDecoder().decode(Library.self, from: data)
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
        let (data, resp) = try await URLSession.shared.data(from: url("api/episodes/\(id)"))
        try check(resp, data)
        return try JSONDecoder().decode(EpisodeDetail.self, from: data)
    }

    static func report(_ text: String, episodeID: Int?, position: Double?) async throws {
        var body: [String: Any] = ["text": text]
        if let episodeID { body["episode_id"] = episodeID }
        if let position { body["position"] = position }
        try await post("api/report", body: body)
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
        let (data, resp) = try await URLSession.shared.data(for: req)
        try check(resp, data)
        return String(decoding: data, as: UTF8.self)
    }

    static func check(_ resp: URLResponse, _ data: Data) throws {
        guard let http = resp as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            let msg = String(decoding: data, as: UTF8.self)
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
        let (data, resp) = try await URLSession.shared.data(from: comps.url!)
        try check(resp, data)
        return try JSONDecoder().decode([SearchResult].self, from: data)
    }
}
