// Draws the A6K Emulator app icon: a mirrorless camera seen from the front, its lens showing a terminal prompt,
// on a macOS-style rounded square. Run: swift Tools/icon/make_icon.swift OUT.png [size]   (default 1024)
// Original artwork: no manufacturer marks. Standalone/build.py renders it into AppIcon.icns; the web page uses
// Standalone/Web/icon.png (256 px) and the README docs/icon.png (512 px), both made with this script and sips.
import AppKit
import CoreGraphics

let args = CommandLine.arguments
guard args.count >= 2 else {
    FileHandle.standardError.write("usage: swift icon.swift OUT.png [size]\n".data(using: .utf8)!)
    exit(2)
}
let size = args.count >= 3 ? Int(args[2]) ?? 1024 : 1024
let s = CGFloat(size) / 1024          // everything below is drawn on a 1024 grid

let space = CGColorSpace(name: CGColorSpace.sRGB)!
guard let ctx = CGContext(data: nil, width: size, height: size, bitsPerComponent: 8, bytesPerRow: 0, space: space,
                          bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { exit(1) }
ctx.scaleBy(x: s, y: s)
ctx.translateBy(x: 0, y: 1024)        // y grows downwards, like the design grid
ctx.scaleBy(x: 1, y: -1)

func color(_ hex: UInt32, _ a: CGFloat = 1) -> CGColor {
    CGColor(srgbRed: CGFloat((hex >> 16) & 255) / 255, green: CGFloat((hex >> 8) & 255) / 255,
            blue: CGFloat(hex & 255) / 255, alpha: a)
}
func linear(_ colors: [CGColor], from: CGPoint, to: CGPoint, in path: CGPath) {
    ctx.saveGState()
    ctx.addPath(path); ctx.clip()
    let gradient = CGGradient(colorsSpace: space, colors: colors as CFArray, locations: nil)!
    ctx.drawLinearGradient(gradient, start: from, end: to, options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
    ctx.restoreGState()
}
func radial(_ colors: [CGColor], center: CGPoint, radius: CGFloat, in path: CGPath) {
    ctx.saveGState()
    ctx.addPath(path); ctx.clip()
    let gradient = CGGradient(colorsSpace: space, colors: colors as CFArray, locations: nil)!
    ctx.drawRadialGradient(gradient, startCenter: center, startRadius: 0, endCenter: center, endRadius: radius,
                           options: [.drawsAfterEndLocation])
    ctx.restoreGState()
}
func rounded(_ rect: CGRect, _ radius: CGFloat) -> CGPath {
    CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil)
}
func circle(_ c: CGPoint, _ r: CGFloat) -> CGPath {
    CGPath(ellipseIn: CGRect(x: c.x - r, y: c.y - r, width: 2 * r, height: 2 * r), transform: nil)
}

// Tile: the macOS icon grid (824 pt square, 185 pt radius, centred), deep blue-graphite with a soft top light.
let tile = rounded(CGRect(x: 100, y: 100, width: 824, height: 824), 185)
ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: 10), blur: 28, color: color(0x000000, 0.45))
ctx.addPath(tile); ctx.setFillColor(color(0x1b2230)); ctx.fillPath()
ctx.restoreGState()
linear([color(0x2c3648), color(0x121722)], from: CGPoint(x: 512, y: 100), to: CGPoint(x: 512, y: 924), in: tile)
radial([color(0xff9f0a, 0.20), color(0xff9f0a, 0)], center: CGPoint(x: 512, y: 610), radius: 420, in: tile)

// Camera body: flat top with the viewfinder corner on the left, a grip on the right (generic mirrorless shape).
let body = rounded(CGRect(x: 196, y: 380, width: 632, height: 352), 54)
    .union(rounded(CGRect(x: 214, y: 318, width: 196, height: 100), 26))                                       // + finder
ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: 18), blur: 30, color: color(0x000000, 0.55))
ctx.addPath(body); ctx.setFillColor(color(0x23272e)); ctx.fillPath()
ctx.restoreGState()
linear([color(0x5a616d), color(0x2b2f37)], from: CGPoint(x: 512, y: 318), to: CGPoint(x: 512, y: 732), in: body)
// leatherette band and grip
let band = rounded(CGRect(x: 196, y: 470, width: 632, height: 200), 0)
ctx.saveGState(); ctx.addPath(body); ctx.clip()
linear([color(0x24282f), color(0x30353d)], from: CGPoint(x: 512, y: 470), to: CGPoint(x: 512, y: 670), in: band)
let grip = rounded(CGRect(x: 700, y: 400, width: 150, height: 330), 60)
linear([color(0x3a3f48), color(0x1f2228)], from: CGPoint(x: 700, y: 0), to: CGPoint(x: 850, y: 0), in: grip)
ctx.restoreGState()
// rim, so the silhouette reads on the dark tile at small sizes
ctx.addPath(body); ctx.setStrokeColor(color(0xffffff, 0.16)); ctx.setLineWidth(4); ctx.strokePath()
// top edge highlight
ctx.addPath(rounded(CGRect(x: 214, y: 381, width: 596, height: 6), 3)); ctx.setFillColor(color(0xffffff, 0.10)); ctx.fillPath()
// shutter button and control dial on the top plate
ctx.addPath(rounded(CGRect(x: 704, y: 352, width: 92, height: 34), 14)); ctx.setFillColor(color(0x2e333b)); ctx.fillPath()
ctx.addPath(rounded(CGRect(x: 720, y: 338, width: 60, height: 22), 10)); ctx.setFillColor(color(0x9aa1ab)); ctx.fillPath()
// the accent: an orange record/self-timer lamp
ctx.addPath(circle(CGPoint(x: 280, y: 450), 13)); ctx.setFillColor(color(0xff9f0a)); ctx.fillPath()

// Lens: barrel rings, then the glass with a terminal prompt on its "screen".
let lensCenter = CGPoint(x: 470, y: 556)
ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: 12), blur: 26, color: color(0x000000, 0.6))
ctx.addPath(circle(lensCenter, 214)); ctx.setFillColor(color(0x101216)); ctx.fillPath()
ctx.restoreGState()
linear([color(0x4a505a), color(0x15181d)], from: CGPoint(x: 470, y: 342), to: CGPoint(x: 470, y: 770), in: circle(lensCenter, 214))
// knurled focus ring
ctx.saveGState()
ctx.addPath(circle(lensCenter, 196)); ctx.addPath(circle(lensCenter, 168)); ctx.clip(using: .evenOdd)
ctx.setFillColor(color(0x1a1d22)); ctx.fill(CGRect(x: 0, y: 0, width: 1024, height: 1024))
ctx.setStrokeColor(color(0x5b626d, 0.55)); ctx.setLineWidth(5)
for i in 0..<72 {
    let a = CGFloat(i) / 72 * 2 * .pi
    ctx.move(to: CGPoint(x: lensCenter.x + cos(a) * 166, y: lensCenter.y + sin(a) * 166))
    ctx.addLine(to: CGPoint(x: lensCenter.x + cos(a) * 198, y: lensCenter.y + sin(a) * 198))
}
ctx.strokePath()
ctx.restoreGState()
// orange index ring (the workbench accent)
ctx.addPath(circle(lensCenter, 160)); ctx.setStrokeColor(color(0xff9f0a)); ctx.setLineWidth(10); ctx.strokePath()
// glass
let glass = circle(lensCenter, 148)
radial([color(0x1d3a5c), color(0x0b1626), color(0x05080d)], center: CGPoint(x: lensCenter.x - 30, y: lensCenter.y - 40),
       radius: 170, in: glass)
// prompt on the glass: ">_" in a terminal green-white
ctx.saveGState()
ctx.addPath(glass); ctx.clip()
ctx.setLineCap(.round); ctx.setLineJoin(.round)
ctx.setStrokeColor(color(0xe8f1ff)); ctx.setLineWidth(26)
ctx.move(to: CGPoint(x: 398, y: 500)); ctx.addLine(to: CGPoint(x: 458, y: 556)); ctx.addLine(to: CGPoint(x: 398, y: 612))
ctx.strokePath()
ctx.setStrokeColor(color(0xff9f0a)); ctx.setLineWidth(24)
ctx.move(to: CGPoint(x: 486, y: 616)); ctx.addLine(to: CGPoint(x: 552, y: 616)); ctx.strokePath()
// glass reflections
ctx.setFillColor(color(0xffffff, 0.16))
ctx.addPath(CGPath(ellipseIn: CGRect(x: 380, y: 432, width: 120, height: 56), transform: nil)); ctx.fillPath()
ctx.setFillColor(color(0xffffff, 0.08))
ctx.addPath(circle(CGPoint(x: 548, y: 658), 22)); ctx.fillPath()
ctx.restoreGState()
ctx.addPath(glass); ctx.setStrokeColor(color(0x000000, 0.6)); ctx.setLineWidth(4); ctx.strokePath()

// Tile rim
ctx.addPath(tile); ctx.setStrokeColor(color(0xffffff, 0.07)); ctx.setLineWidth(3); ctx.strokePath()

guard let image = ctx.makeImage(),
      let data = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]) else { exit(1) }
try! data.write(to: URL(fileURLWithPath: args[1]))
