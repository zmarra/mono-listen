import UIKit
import UniformTypeIdentifiers

/// Share sheet target: sends the shared link to the server's queue and shows the result.
final class ShareViewController: UIViewController {
    private let label = UILabel()

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        label.numberOfLines = 0
        label.textAlignment = .center
        label.font = .preferredFont(forTextStyle: .headline)
        label.text = "Sending to Mono-Listen..."
        label.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(label)
        NSLayoutConstraint.activate([
            label.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            label.centerYAnchor.constraint(equalTo: view.centerYAnchor),
            label.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 24),
            label.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -24),
        ])
        Task { await send() }
    }

    private func sharedLink() async -> String? {
        let items = (extensionContext?.inputItems as? [NSExtensionItem]) ?? []
        for provider in items.flatMap({ $0.attachments ?? [] }) {
            if provider.hasItemConformingToTypeIdentifier(UTType.url.identifier),
               let url = try? await provider.loadItem(forTypeIdentifier: UTType.url.identifier) as? URL {
                return url.absoluteString
            }
            if provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier),
               let text = try? await provider.loadItem(forTypeIdentifier: UTType.plainText.identifier) as? String,
               let range = text.range(of: #"https?://\S+"#, options: .regularExpression) {
                return String(text[range])
            }
        }
        return nil
    }

    private func send() async {
        guard Account.key != nil else {
            return finish("Open Mono-Listen and sign in first.")
        }
        guard let link = await sharedLink() else {
            return finish("No link found to send.")
        }
        do {
            let msg = try await API.add(link)
            finish(msg)
        } catch {
            finish("Couldn't reach the Mono-Listen server: \(error.localizedDescription)")
        }
    }

    @MainActor
    private func finish(_ text: String) {
        label.text = text
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.8) {
            self.extensionContext?.completeRequest(returningItems: nil)
        }
    }
}
