import Foundation
import Vision
import AppKit
let path = CommandLine.arguments[1]
guard let img = NSImage(contentsOfFile: path), let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else { print("load fail"); exit(1) }
let req = VNRecognizeTextRequest()
req.recognitionLevel = .accurate
req.recognitionLanguages = ["zh-Hans", "en-US"]
req.usesLanguageCorrection = false
let handler = VNImageRequestHandler(cgImage: cg, options: [:])
try handler.perform([req])
let W = Double(cg.width), H = Double(cg.height)
for obs in req.results ?? [] {
    guard let c = obs.topCandidates(1).first else { continue }
    let b = obs.boundingBox
    print(String(format: "x=%.0f..%.0f y=%.0f..%.0f conf=%.2f | %@", b.minX * W, b.maxX * W, (1 - b.maxY) * H, (1 - b.minY) * H, c.confidence, c.string))
}
