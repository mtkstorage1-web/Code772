#!/usr/bin/env swift
import AppKit
import CoreGraphics
import Foundation

guard CommandLine.arguments.count >= 2 else {
    fputs("Usage: make_icon.swift <output_png_path>\n", stderr)
    exit(1)
}

let outputPath = CommandLine.arguments[1]
let size = 1024
let rect = CGRect(x: 0, y: 0, width: size, height: size)

guard let ctx = CGContext(
    data: nil,
    width: size,
    height: size,
    bitsPerComponent: 8,
    bytesPerRow: 0,
    space: CGColorSpaceCreateDeviceRGB(),
    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
) else {
    fputs("Failed to create CGContext\n", stderr)
    exit(1)
}

let cs = CGColorSpaceCreateDeviceRGB()

// 1. macOS squircle inset (824x824 centered)
let inset: CGFloat = 100
let cardRect = rect.insetBy(dx: inset, dy: inset)
let cornerRadius: CGFloat = 185
let cardPath = CGPath(roundedRect: cardRect, cornerWidth: cornerRadius, cornerHeight: cornerRadius, transform: nil)

ctx.saveGState()
ctx.addPath(cardPath)
ctx.clip()

// Pure black-dominant monochrome background
let bgColors = [
    CGColor(colorSpace: cs, components: [0.00, 0.00, 0.00, 1.0])!,
    CGColor(colorSpace: cs, components: [0.04, 0.04, 0.04, 1.0])!,
    CGColor(colorSpace: cs, components: [0.00, 0.00, 0.00, 1.0])!,
] as CFArray
if let grad = CGGradient(colorsSpace: cs, colors: bgColors, locations: [0.0, 0.5, 1.0]) {
    ctx.drawLinearGradient(
        grad,
        start: CGPoint(x: inset, y: CGFloat(size) - inset),
        end: CGPoint(x: CGFloat(size) - inset, y: inset),
        options: []
    )
}

let cx: CGFloat = 512
let cy: CGFloat = 512

// 2. Minimalist outer geometric diamond
let outerR: CGFloat = 260
ctx.setStrokeColor(CGColor(colorSpace: cs, components: [1.0, 1.0, 1.0, 1.0])!)
ctx.setLineWidth(28)
ctx.setLineJoin(.miter)
ctx.beginPath()
ctx.move(to: CGPoint(x: cx, y: cy + outerR))
ctx.addLine(to: CGPoint(x: cx + outerR, y: cy))
ctx.addLine(to: CGPoint(x: cx, y: cy - outerR))
ctx.addLine(to: CGPoint(x: cx - outerR, y: cy))
ctx.closePath()
ctx.strokePath()

// 3. Subtle inner geometric diamond
let innerR: CGFloat = 188
ctx.setStrokeColor(CGColor(colorSpace: cs, components: [1.0, 1.0, 1.0, 0.28])!)
ctx.setLineWidth(10)
ctx.beginPath()
ctx.move(to: CGPoint(x: cx, y: cy + innerR))
ctx.addLine(to: CGPoint(x: cx + innerR, y: cy))
ctx.addLine(to: CGPoint(x: cx, y: cy - innerR))
ctx.addLine(to: CGPoint(x: cx - innerR, y: cy))
ctx.closePath()
ctx.strokePath()

// 4. Crisp centered terminal chevron (>)
ctx.setStrokeColor(CGColor(colorSpace: cs, components: [1.0, 1.0, 1.0, 1.0])!)
ctx.setLineWidth(30)
ctx.setLineCap(.square)
ctx.setLineJoin(.miter)
ctx.beginPath()
ctx.move(to: CGPoint(x: cx - 44, y: cy + 64))
ctx.addLine(to: CGPoint(x: cx + 36, y: cy))
ctx.addLine(to: CGPoint(x: cx - 44, y: cy - 64))
ctx.strokePath()

ctx.restoreGState()

// Subtle monochrome hairline border
ctx.addPath(cardPath)
ctx.setStrokeColor(CGColor(colorSpace: cs, components: [1.0, 1.0, 1.0, 0.16])!)
ctx.setLineWidth(6)
ctx.strokePath()

guard let cgImg = ctx.makeImage() else {
    fputs("Failed to make CGImage\n", stderr)
    exit(1)
}
let rep = NSBitmapImageRep(cgImage: cgImg)
guard let png = rep.representation(using: .png, properties: [:]) else {
    fputs("Failed to encode PNG\n", stderr)
    exit(1)
}
try png.write(to: URL(fileURLWithPath: outputPath))
