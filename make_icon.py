#!/usr/bin/env python3
"""Draw the 1024px app icon. Usage: make_icon.py out.png"""

import sys

from AppKit import (NSBezierPath, NSBitmapImageFileTypePNG, NSBitmapImageRep,
                    NSColor, NSDeviceRGBColorSpace, NSGraphicsContext)
from Foundation import NSMakeRect

rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
    None, 1024, 1024, 8, 4, True, False, NSDeviceRGBColorSpace, 0, 0)
NSGraphicsContext.setCurrentContext_(
    NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))


def color(r, g, b):
    return NSColor.colorWithSRGBRed_green_blue_alpha_(r / 255, g / 255, b / 255, 1)


color(52, 70, 232).setFill()
NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
    NSMakeRect(100, 100, 824, 824), 185, 185).fill()

arrow = NSBezierPath.bezierPath()
arrow.setLineWidth_(76)
arrow.setLineCapStyle_(1)
arrow.setLineJoinStyle_(1)
# AppKit's origin is the bottom-left corner.
arrow.moveToPoint_((512, 756))
arrow.lineToPoint_((512, 440))
arrow.moveToPoint_((372, 570))
arrow.lineToPoint_((512, 430))
arrow.lineToPoint_((652, 570))
color(255, 255, 255).setStroke()
arrow.stroke()

tray = NSBezierPath.bezierPath()
tray.setLineWidth_(76)
tray.setLineCapStyle_(1)
tray.moveToPoint_((332, 288))
tray.lineToPoint_((692, 288))
color(255, 176, 32).setStroke()
tray.stroke()

png = rep.representationUsingType_properties_(NSBitmapImageFileTypePNG, {})
png.writeToFile_atomically_(sys.argv[1], True)
