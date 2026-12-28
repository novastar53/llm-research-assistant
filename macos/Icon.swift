// Render a rounded portrait from the repository's robot scientist banner.
import AppKit

let image = NSImage(contentsOfFile: CommandLine.arguments[1])!
let folder = URL(fileURLWithPath: CommandLine.arguments[2])
let scale = image.size.width / 2172
let portrait = NSRect(x: 298 * scale, y: image.size.height - 506 * scale,
                      width: 506 * scale, height: 506 * scale)
for size in [16, 32, 128, 256, 512] {
    for density in [1, 2] {
        let pixels = size * density
        let side = CGFloat(pixels)
        let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels,
                                      bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
                                      isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0,
                                      bitsPerPixel: 0)!
        NSGraphicsContext.saveGraphicsState()
        let context = NSGraphicsContext(bitmapImageRep: bitmap)!
        NSGraphicsContext.current = context
        context.imageInterpolation = .high
        let inset = side * 0.085
        let tile = NSRect(x: inset, y: inset, width: side - 2 * inset, height: side - 2 * inset)
        NSBezierPath(roundedRect: tile, xRadius: side * 0.19, yRadius: side * 0.19).addClip()
        image.draw(in: tile, from: portrait, operation: .copy, fraction: 1)
        NSGraphicsContext.restoreGraphicsState()
        let suffix = density == 2 ? "@2x" : ""
        let file = folder.appendingPathComponent("icon_\(size)x\(size)\(suffix).png")
        try bitmap.representation(using: .png, properties: [:])!.write(to: file)
    }
}
