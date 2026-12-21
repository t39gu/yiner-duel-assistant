import Foundation
import Vision
import AppKit

guard CommandLine.arguments.count >= 2 else { print("[]"); exit(0) }
let url = URL(fileURLWithPath: CommandLine.arguments[1])
var items: [[String: Any]] = []
if let img = NSImage(contentsOf: url),
   let tiff = img.tiffRepresentation,
   let bmp = NSBitmapImageRep(data: tiff),
   let cg = bmp.cgImage {
    let req = VNDetectFaceRectanglesRequest()
    let handler = VNImageRequestHandler(cgImage: cg, options: [:])
    try? handler.perform([req])
    for obs in (req.results ?? []) {
        let bb = obs.boundingBox
        items.append(["x": bb.origin.x, "y": bb.origin.y, "w": bb.size.width, "h": bb.size.height, "conf": obs.confidence])
    }
}
if let data = try? JSONSerialization.data(withJSONObject: items, options: []),
   let str = String(data: data, encoding: .utf8) {
    print(str)
}
