import BackgroundTasks
import SwiftUI
import UserNotifications

final class AppDelegate: NSObject, UIApplicationDelegate {
    static var backgroundCompletion: (() -> Void)?

    func application(_ application: UIApplication,
                     handleEventsForBackgroundURLSession identifier: String,
                     completionHandler: @escaping () -> Void) {
        AppDelegate.backgroundCompletion = completionHandler
        _ = Downloader.shared  // recreate the session so it can deliver finished downloads
    }
}

@main
struct MonoListenApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) var appDelegate
    @StateObject private var store = Store.shared
    @StateObject private var player = Player.shared
    @Environment(\.scenePhase) private var phase

    /// True when this iPhone app is running on a Mac ("Designed for iPhone").
    static let onMac = ProcessInfo.processInfo.isiOSAppOnMac

    init() {
        // Background refresh doesn't run for iPhone apps on a Mac; there the app
        // refreshes on a timer while it's open instead (see body).
        guard !MonoListenApp.onMac else { return }
        BGTaskScheduler.shared.register(forTaskWithIdentifier: "com.zmarra.monolisten.refresh",
                                        using: nil) { task in
            Task { @MainActor in
                await Store.shared.refresh()
                task.setTaskCompleted(success: true)
            }
            MonoListenApp.scheduleRefresh()
        }
    }

    static func scheduleRefresh() {
        guard !onMac else { return }
        let req = BGAppRefreshTaskRequest(identifier: "com.zmarra.monolisten.refresh")
        req.earliestBeginDate = Date(timeIntervalSinceNow: 30 * 60)
        try? BGTaskScheduler.shared.submit(req)
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(store)
                .environmentObject(player)
                .task {
                    _ = try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound])
                    await store.refresh()
                }
                .task {
                    // On the Mac the window often stays open for hours: check for new
                    // episodes every 30 minutes while it's running.
                    guard MonoListenApp.onMac else { return }
                    while !Task.isCancelled {
                        try? await Task.sleep(for: .seconds(30 * 60))
                        await store.refresh()
                    }
                }
        }
        .onChange(of: phase) { _, new in
            if new == .active { Task { await store.refresh() } }
            if new == .background { MonoListenApp.scheduleRefresh() }
        }
    }
}
