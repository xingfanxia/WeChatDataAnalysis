// Experiment (2026-12-02): drive the official WeChat client through the
// accessibility API, one small step per invocation, so each step can be
// observed before the next. Results and the review that followed are in
// docs/fork/send-message.md. Nothing in the backend calls this file, and it
// is not a supported way to send messages: the review found races it cannot
// close. Run it by hand only, against a chat that is safe to message.
//
// Prints structure and booleans only; chat names and text are never printed
// (only compared against the expected target given on the command line).
//
//   swiftc -O -o wxax wxax.swift
//   ./wxax state <target>          what is open, is the input empty
//   ./wxax goto3 <target>          activate WeChat, search, click the exact result with a real
//                                  pointer click, verify the title, give focus back (4-5 s in front)
//   ./wxax goto2 <target>          the same without activating: does NOT work (no result popup)
//   ./wxax type <target> <text>    set the input field, only if the open chat is <target> (background)
//   ./wxax enter <target>          Return key to the process, only if the open chat is <target> (background)
//   ./wxax windows <target>        list windows (masked); close-extra closes non-chat windows
//   ./wxax bgclick-test <target> <file of safe names>   background clicks on session rows: do NOT work
//   goto / search / focus-search / keys-search / enter-search / click are earlier probes kept for the record
//   (goto presses Return in the result popup, which opens a web-search window).
import ApplicationServices
import AppKit

guard AXIsProcessTrusted() else { print("not trusted for accessibility"); exit(2) }
guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: "com.tencent.xinWeChat").first else {
    print("WeChat not running"); exit(3)
}
let pid = app.processIdentifier
let root = AXUIElementCreateApplication(pid)
let args = Array(CommandLine.arguments.dropFirst())

func attr(_ el: AXUIElement, _ name: String) -> AnyObject? {
    var v: AnyObject?
    return AXUIElementCopyAttributeValue(el, name as CFString, &v) == .success ? v : nil
}
func str(_ el: AXUIElement, _ name: String) -> String { (attr(el, name) as? String) ?? "" }
func kids(_ el: AXUIElement) -> [AXUIElement] { (attr(el, kAXChildrenAttribute) as? [AXUIElement]) ?? [] }
func ident(_ el: AXUIElement) -> String { str(el, "AXIdentifier") }

func walk(_ el: AXUIElement, depth: Int = 0, maxDepth: Int = 16, _ visit: (AXUIElement, Int) -> Bool) {
    if !visit(el, depth) || depth >= maxDepth { return }
    for k in kids(el) { walk(k, depth: depth + 1, maxDepth: maxDepth, visit) }
}
func allWindows() -> [AXUIElement] { (attr(root, kAXWindowsAttribute) as? [AXUIElement]) ?? [] }
func find(_ pred: (AXUIElement) -> Bool) -> AXUIElement? {
    var hit: AXUIElement?
    for w in allWindows() {
        walk(w) { el, _ in
            if hit != nil { return false }
            if pred(el) { hit = el; return false }
            return true
        }
        if hit != nil { break }
    }
    return hit
}
func byId(_ id: String) -> AXUIElement? { find { ident($0) == id } }

func frame(_ el: AXUIElement) -> CGRect? {
    guard let p = attr(el, kAXPositionAttribute), let s = attr(el, kAXSizeAttribute) else { return nil }
    var pt = CGPoint.zero, sz = CGSize.zero
    AXValueGetValue(p as! AXValue, .cgPoint, &pt)
    AXValueGetValue(s as! AXValue, .cgSize, &sz)
    return CGRect(origin: pt, size: sz)
}
func maskedId(_ el: AXUIElement) -> String {
    let id = ident(el)
    if id.isEmpty { return "-" }
    if let r = id.range(of: "_item_") { return String(id[..<r.upperBound]) + "<\(id[r.upperBound...].count)>" }
    if id.unicodeScalars.contains(where: { $0.value > 127 }) { return "<non-ascii \(id.count)>" }
    return id
}
func dumpMasked(_ el: AXUIElement, maxDepth: Int, limit: Int = 200) {
    var n = 0
    walk(el, maxDepth: maxDepth) { e, d in
        n += 1
        if n > limit { return false }
        let v = attr(e, kAXValueAttribute) as? String
        print(String(repeating: "  ", count: d) + "\(str(e, kAXRoleAttribute)) id=\(maskedId(e)) title(\(str(e, kAXTitleAttribute).count))" + (v != nil ? " value(\(v!.count))" : "") + " kids=\(kids(e).count)")
        return true
    }
}

/// The WeChat window under a screen point (front-most first): result popups are separate windows.
func windowNumber(at p: CGPoint) -> Int? {
    let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
    for w in list where (w[kCGWindowOwnerPID as String] as? Int32) == pid {
        guard let b = w[kCGWindowBounds as String] as? [String: CGFloat] else { continue }
        let r = CGRect(x: b["X"] ?? 0, y: b["Y"] ?? 0, width: b["Width"] ?? 0, height: b["Height"] ?? 0)
        if r.contains(p) { return w[kCGWindowNumber as String] as? Int }
    }
    return nil
}

/// Click without moving the user's pointer or activating the app: the event
/// goes straight to the WeChat process.
func click(at p: CGPoint, mode: String) {
    let src = CGEventSource(stateID: mode == "hid" ? .hidSystemState : .privateState)
    for type in [CGEventType.leftMouseDown, .leftMouseUp] {
        guard let ev = CGEvent(mouseEventSource: src, mouseType: type, mouseCursorPosition: p, mouseButton: .left) else { continue }
        ev.setIntegerValueField(.mouseEventClickState, value: 1)
        if let wn = windowNumber(at: p) {
            ev.setIntegerValueField(.mouseEventWindowUnderMousePointer, value: Int64(wn))
            ev.setIntegerValueField(.mouseEventWindowUnderMousePointerThatCanHandleThisEvent, value: Int64(wn))
        }
        ev.postToPid(pid)
        usleep(60_000)
    }
}
func key(_ code: CGKeyCode, mode: String) {
    let src = CGEventSource(stateID: mode == "hid" ? .hidSystemState : .privateState)
    for down in [true, false] {
        guard let ev = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: down) else { continue }
        ev.flags = []
        ev.postToPid(pid)
        usleep(40_000)
    }
}

func currentChat() -> String { byId("current_chat_name_label").map { str($0, kAXValueAttribute) } ?? "" }
func input() -> AXUIElement? { byId("chat_input_field") }
func searchField() -> AXUIElement? {
    find { str($0, kAXRoleAttribute) == "AXTextArea" && ident($0) != "chat_input_field" }
}
func printState(_ target: String) {
    let cur = currentChat()
    print("wechat active:", app.isActive, "| frontmost app is WeChat:", NSWorkspace.shared.frontmostApplication?.processIdentifier == pid)
    print("windows:", allWindows().count, "| open chat == target:", cur == target, "| open chat name length:", cur.count)
    if let i = input() { print("input present, length:", str(i, kAXValueAttribute).count, "focused:", (attr(i, kAXFocusedAttribute) as? Bool) ?? false) } else { print("input: not found") }
    if let s = searchField() { print("search field length:", str(s, kAXValueAttribute).count) }
}

switch args.first ?? "" {
case "state":
    printState(args.count > 1 ? args[1] : "")
case "search":
    guard let s = searchField() else { print("no search field"); exit(4) }
    let before = allWindows().count
    let r = AXUIElementSetAttributeValue(s, kAXValueAttribute as CFString, args[1] as CFString)
    print("set search value:", r == .success, "| read back equal:", str(s, kAXValueAttribute) == args[1])
    usleep(1_200_000)
    print("windows before/after:", before, allWindows().count)
    for (i, w) in allWindows().enumerated() {
        print("== window \(i) title(\(str(w, kAXTitleAttribute).count)) subrole=\(str(w, kAXSubroleAttribute))")
        if i > 0 { dumpMasked(w, maxDepth: 8) }
    }
    // anything in the main window whose id mentions search / result
    walk(allWindows()[0]) { e, d in
        let id = ident(e)
        if id.lowercased().contains("search") || id.lowercased().contains("result") {
            print("main-window element:", maskedId(e), str(e, kAXRoleAttribute), "kids=\(kids(e).count)", "matches target:", id.hasSuffix(args[1]))
        }
        return true
    }
case "focus-search":
    guard let s = searchField() else { print("no search field"); exit(4) }
    func cgWindows() -> Int {
        let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] ?? []
        return list.filter { ($0[kCGWindowOwnerPID as String] as? Int32) == pid }.count
    }
    print("on-screen CG windows before:", cgWindows())
    print("focus:", AXUIElementSetAttributeValue(s, kAXFocusedAttribute as CFString, kCFBooleanTrue) == .success)
    usleep(300_000)
    if args.count > 2 && args[2] == "click", let f = frame(s) { click(at: CGPoint(x: f.midX, y: f.midY), mode: "bg"); usleep(400_000) }
    print("set:", AXUIElementSetAttributeValue(s, kAXValueAttribute as CFString, args[1] as CFString) == .success)
    usleep(1_500_000)
    print("search focused:", (attr(s, kAXFocusedAttribute) as? Bool) ?? false, "| AX windows:", allWindows().count, "| on-screen CG windows after:", cgWindows())
    var seen = 0
    for w in allWindows() {
        walk(w) { e, d in
            let id = ident(e)
            if id.hasSuffix(args[1]) || str(e, kAXTitleAttribute).hasPrefix(args[1]) || (attr(e, kAXValueAttribute) as? String) == args[1] {
                seen += 1
                if seen <= 12 { print("candidate:", str(e, kAXRoleAttribute), "id=\(maskedId(e))", "depth=\(d)", "title starts with target:", str(e, kAXTitleAttribute).hasPrefix(args[1])) }
            }
            return true
        }
    }
    print("candidates:", seen)
case "keys-search":
    // Type into the search field with unicode key events sent to the process (no activation).
    guard let s = searchField() else { print("no search field"); exit(4) }
    _ = AXUIElementSetAttributeValue(s, kAXValueAttribute as CFString, "" as CFString)
    _ = AXUIElementSetAttributeValue(s, kAXFocusedAttribute as CFString, kCFBooleanTrue)
    usleep(300_000)
    guard (attr(s, kAXFocusedAttribute) as? Bool) == true else { print("REFUSED: search field is not focused"); exit(6) }
    let src = CGEventSource(stateID: args.count > 2 && args[2] == "hid" ? .hidSystemState : .privateState)
    for ch in args[1] {
        let u = Array(String(ch).utf16)
        for down in [true, false] {
            guard let ev = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: down) else { continue }
            ev.flags = []
            ev.keyboardSetUnicodeString(stringLength: u.count, unicodeString: u)
            ev.postToPid(pid)
            usleep(30_000)
        }
    }
    usleep(1_500_000)
    let inputLen = input().map { str($0, kAXValueAttribute).count } ?? -1
    print("search field equals text:", str(s, kAXValueAttribute) == args[1], "| length:", str(s, kAXValueAttribute).count, "| chat input length:", inputLen, "| AX windows:", allWindows().count)
    var seen = 0
    for w in allWindows() {
        walk(w) { e, d in
            let id = ident(e)
            if e != s && (id.hasSuffix(args[1]) || str(e, kAXTitleAttribute).hasPrefix(args[1]) || (attr(e, kAXValueAttribute) as? String) == args[1]) {
                seen += 1
                if seen <= 12 { print("candidate:", str(e, kAXRoleAttribute), "id=\(maskedId(e))", "depth=\(d)") }
            }
            return true
        }
    }
    print("candidates:", seen)
case "enter-search":
    guard let s = searchField(), (attr(s, kAXFocusedAttribute) as? Bool) == true else { print("REFUSED: search field is not focused"); exit(6) }
    key(36, mode: "bg")
    usleep(1_200_000)
    printState(args[1])
case "goto":
    // Foreground navigation: activate, search, Return, verify, give focus back.
    let target = args[1]
    let previous = NSWorkspace.shared.frontmostApplication
    let t0 = Date()
    app.activate(options: [])
    var waited = 0
    while NSWorkspace.shared.frontmostApplication?.processIdentifier != pid && waited < 20 { usleep(100_000); waited += 1 }
    print("activated:", NSWorkspace.shared.frontmostApplication?.processIdentifier == pid)
    defer {
        previous?.activate(options: [])
        print("foreground seconds:", String(format: "%.1f", Date().timeIntervalSince(t0)), "| restored previous app:", previous != nil)
    }
    guard let s = searchField() else { print("no search field"); exit(4) }
    _ = AXUIElementSetAttributeValue(s, kAXValueAttribute as CFString, "" as CFString)
    _ = AXUIElementSetAttributeValue(s, kAXFocusedAttribute as CFString, kCFBooleanTrue)
    if let f = frame(s) { click(at: CGPoint(x: f.midX, y: f.midY), mode: "bg") }
    usleep(300_000)
    let src = CGEventSource(stateID: .privateState)
    for ch in target {
        let u = Array(String(ch).utf16)
        for down in [true, false] {
            guard let ev = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: down) else { continue }
            ev.flags = []
            ev.keyboardSetUnicodeString(stringLength: u.count, unicodeString: u)
            ev.postToPid(pid)
            usleep(25_000)
        }
    }
    usleep(1_300_000)
    print("search field equals target:", str(s, kAXValueAttribute) == target, "| AX windows:", allWindows().count)
    var seen = 0
    for (wi, w) in allWindows().enumerated() {
        walk(w) { e, d in
            let id = ident(e)
            let lower = id.lowercased()
            if e != s && (id.hasSuffix(target) || lower.contains("search") || lower.contains("result")) {
                seen += 1
                if seen <= 25 { print("win\(wi) depth\(d):", str(e, kAXRoleAttribute), "id=\(id.hasSuffix(target) ? String(id.dropLast(target.count)) + "<TARGET>" : maskedId(e))", "kids=\(kids(e).count)") }
            }
            return true
        }
    }
    print("search-related elements:", seen)
    key(36, mode: "bg")
    usleep(1_000_000)
    printState(target)
case "windows":
    let target = args.count > 1 ? args[1] : ""
    for (i, w) in allWindows().enumerated() {
        var n = 0, chatLabel = "", hasInput = false, ids: [String] = []
        walk(w) { e, _ in
            n += 1
            let id = ident(e)
            if id == "current_chat_name_label" { chatLabel = str(e, kAXValueAttribute) }
            if id == "chat_input_field" { hasInput = true }
            if !id.isEmpty && ids.count < 14 && !ids.contains(maskedId(e)) && id != "virtual_cell" { ids.append(maskedId(e)) }
            return n < 400
        }
        let title = str(w, kAXTitleAttribute)
        print("window \(i): subrole=\(str(w, kAXSubroleAttribute)) title(\(title.count)) title==target:\(title == target) elements=\(n) chatLabel==target:\(chatLabel == target) chatLabelLen=\(chatLabel.count) hasInput=\(hasInput) main=\((attr(w, kAXMainAttribute) as? Bool) ?? false)")
        print("   ids:", ids.joined(separator: ", "))
    }
case "close-extra":
    // Close windows that are not the main chat window (ones this spike opened).
    for w in allWindows() {
        var hasInput = false
        walk(w) { e, _ in if ident(e) == "chat_input_field" { hasInput = true }; return !hasInput }
        if hasInput { continue }
        if let b = attr(w, kAXCloseButtonAttribute) { print("closed extra window:", AXUIElementPerformAction(b as! AXUIElement, kAXPressAction as CFString) == .success) }
    }
case "goto2", "goto3":
    // goto2: background only. goto3: activate WeChat first (the result popup only shows for the active app).
    let target = args[1]
    let previous = NSWorkspace.shared.frontmostApplication
    let t0 = Date()
    let foreground = args[0] == "goto3"
    if foreground { app.activate(options: []); usleep(400_000) }
    defer {
        if foreground {
            previous?.activate(options: [])
            print("foreground seconds:", String(format: "%.1f", Date().timeIntervalSince(t0)), "| previous app was WeChat:", previous?.processIdentifier == pid)
        }
    }
    guard let s = searchField() else { print("no search field"); exit(4) }
    _ = AXUIElementSetAttributeValue(s, kAXValueAttribute as CFString, "" as CFString)
    _ = AXUIElementSetAttributeValue(s, kAXFocusedAttribute as CFString, kCFBooleanTrue)
    usleep(150_000)
    if let f = frame(s) { click(at: CGPoint(x: f.midX, y: f.midY), mode: "bg") }
    usleep(350_000)
    print("search focused after click:", (attr(s, kAXFocusedAttribute) as? Bool) ?? false)
    if (attr(s, kAXFocusedAttribute) as? Bool) != true {
        _ = AXUIElementSetAttributeValue(s, kAXFocusedAttribute as CFString, kCFBooleanTrue)
        usleep(150_000)
    }
    guard (attr(s, kAXFocusedAttribute) as? Bool) == true else { print("REFUSED: search field did not take focus"); exit(6) }
    let src = CGEventSource(stateID: .privateState)
    for ch in target {
        let u = Array(String(ch).utf16)
        for down in [true, false] {
            guard let ev = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: down) else { continue }
            ev.flags = []
            ev.keyboardSetUnicodeString(stringLength: u.count, unicodeString: u)
            ev.postToPid(pid)
            usleep(25_000)
        }
    }
    usleep(1_300_000)
    var items: [(String, AXUIElement)] = []
    for w in allWindows() {
        walk(w) { e, _ in
            let id = ident(e)
            if id.hasPrefix("search_item_") { items.append((id, e)) }
            return true
        }
    }
    let kinds = items.map { id, _ -> String in
        let rest = id.dropFirst("search_item_".count)
        let kind = rest.split(separator: "_").first.map(String.init) ?? "?"
        return id.hasSuffix(target) ? kind + ":<TARGET>" : kind + ":<\(rest.count)>"
    }
    print("search items:", kinds.joined(separator: " "))
    let exact = items.filter { $0.0.hasSuffix("_" + target) }
    guard exact.count == 1, let f = frame(exact[0].1) else {
        print("REFUSED: need exactly one result named like the target, found", exact.count)
        _ = AXUIElementSetAttributeValue(s, kAXValueAttribute as CFString, "" as CFString)
        key(53, mode: "bg")
        if foreground { previous?.activate(options: []) }
        exit(7)
    }
    let pt = CGPoint(x: f.midX, y: f.midY)
    // Attempt 1: hover first, then click, all addressed to the process.
    let psrc = CGEventSource(stateID: .privateState)
    if let mv = CGEvent(mouseEventSource: psrc, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left) {
        if let wn = windowNumber(at: pt) {
            mv.setIntegerValueField(.mouseEventWindowUnderMousePointer, value: Int64(wn))
            mv.setIntegerValueField(.mouseEventWindowUnderMousePointerThatCanHandleThisEvent, value: Int64(wn))
        }
        mv.postToPid(pid)
        usleep(150_000)
    }
    click(at: pt, mode: "bg")
    usleep(900_000)
    var how = "hover+click to process"
    if currentChat() != target && foreground {
        // Attempt 2: a real pointer click (moves the pointer for a moment, then puts it back).
        how = "real pointer click"
        let saved = CGEvent(source: nil)?.location ?? .zero
        let hsrc = CGEventSource(stateID: .hidSystemState)
        for type in [CGEventType.mouseMoved, .leftMouseDown, .leftMouseUp] {
            if let ev = CGEvent(mouseEventSource: hsrc, mouseType: type, mouseCursorPosition: pt, mouseButton: .left) {
                ev.setIntegerValueField(.mouseEventClickState, value: 1)
                ev.post(tap: .cghidEventTap)
                usleep(80_000)
            }
        }
        CGWarpMouseCursorPosition(saved)
        usleep(900_000)
    }
    print("opened target chat:", currentChat() == target, "| method:", how)
    printState(target)
    print("AX windows:", allWindows().count)
case "bgclick-test":
    // Can a visible session be opened without activating WeChat? Uses a session with no unread
    // messages (names from a file, never printed), then comes back to the target.
    let target = args[1]
    let safe = Set((try? String(contentsOfFile: args[2], encoding: .utf8))?.split(separator: "\n").map(String.init) ?? [])
    let start = currentChat()
    var pick: (String, AXUIElement)?
    var targetItem: AXUIElement?
    for w in allWindows() {
        walk(w) { e, _ in
            let id = ident(e)
            guard id.hasPrefix("session_item_") else { return true }
            let name = String(id.dropFirst("session_item_".count))
            if name == target { targetItem = e }
            if pick == nil && safe.contains(name) && name != start && name != target { pick = (name, e) }
            return true
        }
    }
    print("target visible in session list:", targetItem != nil, "| safe candidate visible:", pick != nil, "| WeChat frontmost:", NSWorkspace.shared.frontmostApplication?.processIdentifier == pid)
    guard let (name, el) = pick, let f = frame(el) else { exit(5) }
    click(at: CGPoint(x: f.midX, y: f.midY), mode: "bg")
    usleep(900_000)
    print("background click opened the other chat:", currentChat() == name)
    if let t = targetItem, let tf = frame(t) {
        click(at: CGPoint(x: tf.midX, y: tf.midY), mode: "bg")
        usleep(900_000)
        print("background click back to target:", currentChat() == target)
    }
    printState(target)
case "clear-search":
    guard let s = searchField() else { print("no search field"); exit(4) }
    print("cleared:", AXUIElementSetAttributeValue(s, kAXValueAttribute as CFString, "" as CFString) == .success)
case "click":
    let wanted = args[1] + args[2]
    guard let el = find({ ident($0) == wanted }), let f = frame(el) else { print("element not found"); exit(5) }
    print("element found, size:", Int(f.width), "x", Int(f.height))
    click(at: CGPoint(x: f.midX, y: f.midY), mode: args.count > 3 ? args[3] : "bg")
    usleep(900_000)
    printState(args[2])
case "type":
    guard currentChat() == args[1] else { print("REFUSED: open chat is not the target"); exit(6) }
    guard let i = input() else { print("no input"); exit(4) }
    let r = AXUIElementSetAttributeValue(i, kAXValueAttribute as CFString, args[2] as CFString)
    usleep(300_000)
    print("set input:", r == .success, "| read back equal:", str(i, kAXValueAttribute) == args[2])
case "enter":
    guard currentChat() == args[1] else { print("REFUSED: open chat is not the target"); exit(6) }
    guard let i = input() else { print("no input"); exit(4) }
    let before = str(i, kAXValueAttribute).count
    key(36, mode: args.count > 2 ? args[2] : "bg")
    usleep(900_000)
    print("input length before/after Return:", before, str(i, kAXValueAttribute).count)
default:
    print("unknown command")
}
