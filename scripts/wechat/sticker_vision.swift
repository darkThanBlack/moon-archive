import Foundation
import AppKit
import Vision

let dir = CommandLine.arguments[1]
let outPath = CommandLine.arguments[2]
let fm = FileManager.default
let files = (try fm.contentsOfDirectory(atPath: dir)).filter {
    $0.hasSuffix(".gif") || $0.hasSuffix(".jpg") || $0.hasSuffix(".png")
}.sorted()

var done = Set<String>()
if let data = try? String(contentsOfFile: outPath, encoding: .utf8) {
    for l in data.split(separator: "\n") {
        if let d = l.data(using: .utf8),
           let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
           let m = j["md5"] as? String { done.insert(m) }
    }
}
if !fm.fileExists(atPath: outPath) { fm.createFile(atPath: outPath, contents: nil) }
let out = FileHandle(forWritingAtPath: outPath)!
out.seekToEndOfFile()

var n = 0
for f in files {
    let md5 = (f as NSString).deletingPathExtension
    if done.contains(md5) { continue }
    let path = dir + "/" + f
    guard let img = NSImage(contentsOfFile: path),
          let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else { continue }
    let h = VNImageRequestHandler(cgImage: cg, options: [:])
    var ocr: [String] = []
    var labels: [[String: Any]] = []
    let treq = VNRecognizeTextRequest()
    treq.recognitionLanguages = ["zh-Hans", "en-US"]
    treq.recognitionLevel = .accurate
    try? h.perform([treq])
    for o in (treq.results ?? []) {
        if let c = o.topCandidates(1).first { ocr.append(c.string) }
    }
    let creq = VNClassifyImageRequest()
    try? h.perform([creq])
    for o in (creq.results ?? []) where o.confidence >= 0.3 {
        labels.append(["id": o.identifier, "c": Double(o.confidence)])
    }
    if labels.count > 8 { labels = Array(labels.prefix(8)) }
    let rec: [String: Any] = ["md5": md5, "ocr": ocr, "labels": labels]
    if let js = try? JSONSerialization.data(withJSONObject: rec, options: []) {
        out.write(js); out.write("\n".data(using: .utf8)!)
    }
    n += 1
    if n % 50 == 0 { print("progress \(n)"); fflush(stdout) }
}
out.closeFile()
print("done \(n)")
