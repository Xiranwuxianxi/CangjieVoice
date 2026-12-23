"""画安装窗口的底图（改了文字或样子才要重跑）：python background.py 输出目录"""
import sys

from AppKit import (NSBezierPath, NSBitmapImageRep, NSColor, NSFont, NSFontAttributeName, NSForegroundColorAttributeName, NSGraphicsContext,
                    NSMakeRect, NSString)

W, H = 600, 420


def text(s, y, size, color, bold=False):
    font = NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size)
    t, attrs = NSString.stringWithString_(s), {NSFontAttributeName: font, NSForegroundColorAttributeName: color}
    t.drawAtPoint_withAttributes_(((W - t.sizeWithAttributes_(attrs).width) / 2, H - y), attrs)


for scale, name in ((1, "background.png"), (2, "background@2x.png")):
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, W * scale, H * scale, 8, 4, True, False, "NSDeviceRGBColorSpace", 0, 0)
    rep.setSize_((W, H))
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    NSColor.whiteColor().set()
    NSBezierPath.fillRect_(NSMakeRect(0, 0, W, H))
    dark, dim, main = (NSColor.colorWithSRGBRed_green_blue_alpha_(*c, 1) for c in ((.02, .17, .21), (.31, .39, .44), (0, .45, .54)))
    text("把左边的图标拖到右边", 56, 22, dark, True)
    text("然后到“应用程序”里打开它", 82, 13, dim)
    main.set()
    arrow = NSBezierPath.bezierPath()
    arrow.setLineWidth_(5)
    arrow.setLineCapStyle_(1)
    arrow.setLineJoinStyle_(1)
    y = H - 190
    for a, b in (((262, y), (336, y)), ((318, y + 17), (336, y)), ((318, y - 17), (336, y))):
        arrow.moveToPoint_(a)
        arrow.lineToPoint_(b)
    arrow.stroke()
    NSGraphicsContext.restoreGraphicsState()
    rep.representationUsingType_properties_(4, None).writeToFile_atomically_(f"{sys.argv[1]}/{name}", True)
