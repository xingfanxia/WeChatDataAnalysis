// Read-only probe of the WeChat accessibility tree. Never activates the app,
// never performs an action. Prints roles and structure only: titles and
// values are reduced to their length, because they hold chat names and text.
import ApplicationServices
import AppKit

let trusted = AXIsProcessTrusted()
print("AXIsProcessTrusted:", trusted)
guard trusted else { exit(2) }

guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: "com.tencent.xinWeChat").first else {
    print("WeChat not running"); exit(3)
}
print("pid:", app.processIdentifier, "active:", app.isActive, "hidden:", app.isHidden)
let root = AXUIElementCreateApplication(app.processIdentifier)

func attr(_ el: AXUIElement, _ name: String) -> AnyObject? {
    var v: AnyObject?
    return AXUIElementCopyAttributeValue(el, name as CFString, &v) == .success ? v : nil
}
func names(_ el: AXUIElement) -> [String] {
    var arr: CFArray?
    AXUIElementCopyAttributeNames(el, &arr)
    return (arr as? [String]) ?? []
}
func actions(_ el: AXUIElement) -> [String] {
    var arr: CFArray?
    AXUIElementCopyActionNames(el, &arr)
    return (arr as? [String]) ?? []
}
func settable(_ el: AXUIElement, _ name: String) -> Bool {
    var b: DarwinBoolean = false
    return AXUIElementIsAttributeSettable(el, name as CFString, &b) == .success && b.boolValue
}

var count = 0
let maxDepth = Int(CommandLine.arguments.dropFirst().first ?? "7") ?? 7
func dump(_ el: AXUIElement, _ depth: Int) {
    count += 1
    if count > 600 { return }
    let role = (attr(el, kAXRoleAttribute) as? String) ?? "?"
    let sub = (attr(el, kAXSubroleAttribute) as? String) ?? ""
    let title = (attr(el, kAXTitleAttribute) as? String) ?? ""
    let desc = (attr(el, kAXDescriptionAttribute) as? String) ?? ""
    var ident = (attr(el, "AXIdentifier") as? String) ?? ""
    // Identifiers of list cells embed the chat name: keep the static prefix only.
    for prefix in ["session_item_", "chat_item_", "contact_item_", "search_item_"] where ident.hasPrefix(prefix) {
        ident = prefix + "<\(ident.count - prefix.count)>"
    }
    if ident.unicodeScalars.contains(where: { $0.value > 127 }) { ident = "<non-ascii \(ident.count)>" }
    var valueInfo = ""
    if let v = attr(el, kAXValueAttribute) {
        if let s = v as? String { valueInfo = "value:str(\(s.count))" } else { valueInfo = "value:\(type(of: v))" }
    }
    let kids = (attr(el, kAXChildrenAttribute) as? [AXUIElement]) ?? []
    let acts = actions(el).map { $0.replacingOccurrences(of: "AX", with: "") }.joined(separator: ",")
    let canSet = settable(el, kAXValueAttribute) ? " settable" : ""
    let focused = (attr(el, kAXFocusedAttribute) as? Bool) == true ? " focused" : ""
    let pad = String(repeating: "  ", count: depth)
    print("\(pad)\(role)\(sub.isEmpty ? "" : "/" + sub) id=\(ident.isEmpty ? "-" : ident) title(\(title.count)) desc(\(desc.count)) \(valueInfo)\(canSet)\(focused) kids=\(kids.count) acts=[\(acts)]")
    if depth >= maxDepth { return }
    for k in kids.prefix(14) { dump(k, depth + 1) }
}

let windows = (attr(root, kAXWindowsAttribute) as? [AXUIElement]) ?? []
print("windows:", windows.count, "app attrs:", names(root).count)
for (i, w) in windows.enumerated() {
    print("== window \(i) minimized:", (attr(w, kAXMinimizedAttribute) as? Bool) ?? false)
    dump(w, 0)
}
print("elements printed:", min(count, 600))
