// Print the CGWindowID of the largest on-screen window owned by a PID.
// Usage: window_id <pid>
import CoreGraphics
import Foundation

guard CommandLine.arguments.count == 2, let pid = Int32(CommandLine.arguments[1]) else {
    FileHandle.standardError.write("usage: window_id <pid>\n".data(using: .utf8)!)
    exit(2)
}

let options: CGWindowListOption = [.optionAll, .excludeDesktopElements]
let windows = (CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]]) ?? []
let owned = windows.filter { ($0[kCGWindowOwnerPID as String] as? Int32) == pid }

func area(_ window: [String: Any]) -> Double {
    let bounds = window[kCGWindowBounds as String] as? [String: Double] ?? [:]
    return (bounds["Width"] ?? 0) * (bounds["Height"] ?? 0)
}

guard let largest = owned.max(by: { area($0) < area($1) }),
      let windowNumber = largest[kCGWindowNumber as String] as? Int else {
    FileHandle.standardError.write("no window for pid \(pid)\n".data(using: .utf8)!)
    exit(1)
}
print(windowNumber)
