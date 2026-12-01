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

    init() {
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
        }
        .onChange(of: phase) { _, new in
            if new == .active { Task { await store.refresh() } }
            if new == .background { MonoListenApp.scheduleRefresh() }
        }
    }
}
