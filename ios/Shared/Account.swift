import Foundation
import Security

/// The signed-in listener's login key, kept in the Keychain and shared with the Share
/// extension (same keychain access group).
enum Account {
    private static let service = "com.zmarra.monolisten.login"
    private static let account = "key"

    /// "<team id>." from Info.plist (AppIdentifierPrefix), plus the shared group name.
    private static var accessGroup: String? {
        guard let prefix = Bundle.main.object(forInfoDictionaryKey: "AppIdentifierPrefix") as? String,
              !prefix.isEmpty, !prefix.hasPrefix("$(") else { return nil }
        return prefix + "com.zmarra.monolisten.shared"
    }

    private static func query() -> [String: Any] {
        var q: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                kSecAttrService as String: service,
                                kSecAttrAccount as String: account]
        if let accessGroup { q[kSecAttrAccessGroup as String] = accessGroup }
        return q
    }

    static var key: String? {
        var q = query()
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: AnyObject?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess,
              let data = out as? Data else { return nil }
        let k = String(decoding: data, as: UTF8.self)
        return k.isEmpty ? nil : k
    }

    static func save(_ key: String) {
        SecItemDelete(query() as CFDictionary)
        var q = query()
        q[kSecValueData as String] = Data(key.utf8)
        // Readable after the first unlock, so background refresh and downloads still work.
        q[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
        SecItemAdd(q as CFDictionary, nil)
    }

    static func signOut() { SecItemDelete(query() as CFDictionary) }
}
