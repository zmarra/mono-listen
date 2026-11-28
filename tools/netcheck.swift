// Prints the Mac's current network path as JSON, using the same signal macOS
// apps use to avoid metered networks: an iPhone/iPad Personal Hotspot is "expensive".
import Foundation
import Network

let monitor = NWPathMonitor()
let done = DispatchSemaphore(value: 0)
monitor.pathUpdateHandler = { path in
    let types = [NWInterface.InterfaceType.wifi, .wiredEthernet, .cellular, .other]
        .filter { path.usesInterfaceType($0) }
        .map { "\($0)" }
    let out: [String: Any] = [
        "satisfied": path.status == .satisfied,
        "expensive": path.isExpensive,
        "constrained": path.isConstrained,
        "interfaces": types,
    ]
    let data = try! JSONSerialization.data(withJSONObject: out)
    print(String(decoding: data, as: UTF8.self))
    done.signal()
}
monitor.start(queue: .global())
_ = done.wait(timeout: .now() + 3)
