import SwiftUI
import WebKit

@main
struct OpenRailFanAIApp: App {
    var body: some Scene {
        WindowGroup {
            RootView()
        }
    }
}

private struct BackendStatus: Decodable {
    let port: Int
    let ready: Bool
    let error: String
}

final class BackendController: ObservableObject {
    @Published var url: URL? = nil
    @Published var errorMessage: String? = nil

    private var timer: Timer?

    func boot() {
        errorMessage = nil
        let bundle = Bundle.main
        let webappDir = bundle.resourceURL?.appendingPathComponent("webapp").path ?? ""
        let dictSrc = bundle.resourceURL?.appendingPathComponent("dict/dict.db").path ?? ""
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first!
        let dataDir = appSupport.appendingPathComponent("OpenRailFanAI", isDirectory: true).path

        DispatchQueue.global(qos: .userInitiated).async {
            var err: NSError?
            let started = PythonBridge.startBackend(withWebappDir: webappDir, dataDir: dataDir, dictSrc: dictSrc, error: &err)
            DispatchQueue.main.async {
                if !started {
                    self.errorMessage = err?.localizedDescription ?? "本地服务启动失败"
                } else {
                    self.startPolling()
                }
            }
        }
    }

    private func startPolling() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { [weak self] t in
            guard let self else { t.invalidate(); return }
            let raw = PythonBridge.pollStatusJSON()
            guard let data = raw.data(using: .utf8),
                  let status = try? JSONDecoder().decode(BackendStatus.self, from: data) else { return }
            if !status.error.isEmpty {
                t.invalidate()
                self.errorMessage = status.error
            } else if status.ready && status.port > 0 {
                t.invalidate()
                self.url = URL(string: "http://127.0.0.1:\(status.port)/")
            }
        }
    }
}

struct RootView: View {
    @StateObject private var backend = BackendController()
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        ZStack {
            (scheme == .dark ? Color(red: 0.04, green: 0.05, blue: 0.07) : Color(red: 0.95, green: 0.96, blue: 0.97))
                .ignoresSafeArea()

            if let url = backend.url {
                RailWebView(url: url)
                    .ignoresSafeArea(.container, edges: .bottom)
            } else if let error = backend.errorMessage {
                VStack(spacing: 16) {
                    Image("BrandLogo")
                        .resizable()
                        .scaledToFit()
                        .frame(width: 72, height: 72)
                        .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
                    Text("服务启动失败")
                        .font(.headline)
                    Text(error)
                        .font(.footnote)
                        .foregroundColor(.secondary)
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 28)
                    Button("重试") { backend.boot() }
                        .buttonStyle(.borderedProminent)
                }
            } else {
                // Pure brand splash screen: only logo + slogan, no technical stage text.
                VStack(spacing: 20) {
                    Image("BrandLogo")
                        .resizable()
                        .scaledToFit()
                        .frame(width: 96, height: 96)
                        .clipShape(RoundedRectangle(cornerRadius: 24, style: .continuous))
                    Text("让铁路出行更简单")
                        .font(.system(size: 18, weight: .medium))
                        .tracking(1.2)
                        .foregroundColor(.secondary)
                }
            }
        }
        .onAppear {
            if backend.url == nil && backend.errorMessage == nil {
                backend.boot()
            }
        }
    }
}

struct RailWebView: UIViewRepresentable {
    let url: URL

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeUIView(context: Context) -> WKWebView {
        let cfg = WKWebViewConfiguration()
        cfg.allowsInlineMediaPlayback = true
        let webView = WKWebView(frame: .zero, configuration: cfg)
        webView.navigationDelegate = context.coordinator
        webView.uiDelegate = context.coordinator
        webView.allowsBackForwardNavigationGestures = true
        webView.isOpaque = false
        webView.backgroundColor = .clear
        webView.scrollView.backgroundColor = .clear
        webView.load(URLRequest(url: url))
        return webView
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {}

    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate {
        func webView(_ webView: WKWebView,
                     decidePolicyFor navigationAction: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            if let target = navigationAction.request.url,
               let host = target.host,
               host != "127.0.0.1" && host != "localhost" {
                UIApplication.shared.open(target)
                decisionHandler(.cancel)
                return
            }
            decisionHandler(.allow)
        }
    }
}
