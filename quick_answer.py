#!/usr/bin/env python3
"""
QuickAnswer - Instant Learning Helper for macOS

Shift+Cmd+3: macOS screenshot -> saved to screenshots folder -> AI analyzes -> Shows answer popup

Requires:
  - OPENAI_API_KEY in .env file or environment
  - macOS Screen Recording permission (for screenshots)
"""

import os
import sys
import base64
import time
import subprocess
import threading
from pathlib import Path

from AppKit import (
    NSApplication, NSPanel, NSScreen, NSColor, NSFont,
    NSTextField, NSView, NSBezierPath, NSEvent, NSLeftMouseDownMask,
    NSFloatingWindowLevel, NSScreenSaverWindowLevel, NSWindowStyleMaskBorderless,
    NSApplicationActivationPolicyRegular,
    NSStatusBar, NSMenu, NSMenuItem, NSVariableStatusItemLength,
    NSWindowCollectionBehaviorCanJoinAllSpaces,
    NSWindowCollectionBehaviorFullScreenAuxiliary,
)
from Foundation import NSMakeRect, NSObject, NSTimer
from PyObjCTools import AppHelper
from openai import OpenAI


SCREENSHOT_DIR = Path(__file__).parent / 'screenshots'


def _load_env():
    """Load API key from .env file next to this script."""
    env_path = Path(__file__).parent / '.env'
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                key, val = line.split('=', 1)
                os.environ.setdefault(key.strip(), val.strip())


class RoundedView(NSView):
    """A view with rounded corners and a colored background."""

    _bg_color = None
    _accent_color = None

    def setColors_(self, colors):
        self._bg_color, self._accent_color = colors

    def drawRect_(self, rect):
        if self._bg_color:
            path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                self.bounds(), 8, 8
            )
            self._bg_color.set()
            path.fill()
        if self._accent_color:
            accent_rect = NSMakeRect(0, 0, 4, self.bounds().size.height)
            accent_path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                accent_rect, 2, 2
            )
            self._accent_color.set()
            accent_path.fill()


class TimerDelegate(NSObject):
    """NSObject subclass to handle NSTimer callbacks."""

    app = None
    _pending_funcs = []

    def checkScreenshots_(self, timer):
        if self.app:
            self.app._check_screenshots()

    def runPending_(self, obj):
        """Called on main thread via performSelectorOnMainThread."""
        import threading
        print(f"  runPending on thread: {threading.current_thread().name}")
        while self._pending_funcs:
            func = self._pending_funcs.pop(0)
            func()

    def autoClose_(self, timer):
        if self.app:
            self.app._close_panel()


class AppDelegate(NSObject):
    """NSApplicationDelegate — sets up UI after launch, cleans up on quit."""

    quick_answer = None

    def applicationDidFinishLaunching_(self, notification):
        if self.quick_answer:
            self.quick_answer._setup_status_item()
            self.quick_answer._start_polling()
            print("=" * 42)
            print("  QuickAnswer is running!")
            print("  Shift+Cmd+3  ->  Screenshot & Answer")
            print("  Screenshots saved to: screenshots/")
            print("  Click 'Q' in menu bar to quit")
            print("=" * 42)

    def applicationWillTerminate_(self, notification):
        if self.quick_answer:
            self.quick_answer._restore_screenshot_location()
            print("  Screenshot location restored. Goodbye!")
        try:
            open('/tmp/quickanswer.log', 'w').close()
        except Exception:
            pass


class QuickAnswer:
    def __init__(self):
        _load_env()
        if not os.environ.get('OPENAI_API_KEY'):
            print("Error: OPENAI_API_KEY not set")
            print("  Put your key in .env file:")
            print("  OPENAI_API_KEY=sk-...")
            sys.exit(1)

        self.client = OpenAI()
        self.panel = None
        self.busy = False
        self.close_timer = None
        self.seen_files = set()
        self._original_screenshot_loc = None
        self._click_monitor = None
        self._local_monitor = None

        # Create NSObject delegate for timer callbacks
        self.delegate = TimerDelegate.alloc().init()
        self.delegate.app = self

        # Track existing screenshots so we don't process old ones
        SCREENSHOT_DIR.mkdir(exist_ok=True)
        for f in SCREENSHOT_DIR.glob('*.png'):
            self.seen_files.add(f.name)
        print(f"  Existing screenshots: {len(self.seen_files)}")

        # Set macOS screenshot location to our folder
        self._set_screenshot_location(str(SCREENSHOT_DIR))

        # macOS app setup: no dock icon, no focus stealing
        self.ns_app = NSApplication.sharedApplication()
        self.ns_app.setActivationPolicy_(NSApplicationActivationPolicyRegular)

        # Set up app delegate — it will create status item and start polling
        # after the app finishes launching (applicationDidFinishLaunching)
        self.app_delegate = AppDelegate.alloc().init()
        self.app_delegate.quick_answer = self
        self.ns_app.setDelegate_(self.app_delegate)

        AppHelper.runEventLoop()

    def _setup_status_item(self):
        """Create a menu bar status item with a dropdown menu."""
        status_bar = NSStatusBar.systemStatusBar()
        self.status_item = status_bar.statusItemWithLength_(NSVariableStatusItemLength)
        self.status_item.setTitle_("Q")
        self.status_item.setHighlightMode_(True)

        menu = NSMenu.alloc().init()

        title_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "QuickAnswer", None, ""
        )
        title_item.setEnabled_(False)
        menu.addItem_(title_item)

        menu.addItem_(NSMenuItem.separatorItem())

        quit_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Quit", "terminate:", "q"
        )
        menu.addItem_(quit_item)

        self.status_item.setMenu_(menu)

    def _start_polling(self):
        """Start polling the screenshots folder every 1.5 seconds."""
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            1.5, self.delegate, 'checkScreenshots:', None, True
        )

    def _set_screenshot_location(self, path):
        """Change macOS screenshot save location."""
        try:
            result = subprocess.run(
                ['defaults', 'read', 'com.apple.screencapture', 'location'],
                capture_output=True, text=True
            )
            if result.returncode == 0:
                loc = result.stdout.strip()
                if loc != path:
                    self._original_screenshot_loc = loc
        except Exception:
            pass

        subprocess.run(
            ['defaults', 'write', 'com.apple.screencapture', 'location', path],
            capture_output=True
        )
        print(f"  Screenshot location set to: {path}")

    def _restore_screenshot_location(self):
        """Restore original macOS screenshot location on exit."""
        if self._original_screenshot_loc:
            subprocess.run(
                ['defaults', 'write', 'com.apple.screencapture', 'location',
                 self._original_screenshot_loc],
                capture_output=True
            )
        else:
            subprocess.run(
                ['defaults', 'delete', 'com.apple.screencapture', 'location'],
                capture_output=True
            )

    def _check_screenshots(self):
        """Poll for new screenshot files."""
        if self.busy:
            return
        try:
            for f in sorted(SCREENSHOT_DIR.glob('*.png')):
                if f.name not in self.seen_files:
                    print(f"  New screenshot: {f.name}")
                    self.seen_files.add(f.name)
                    threading.Thread(
                        target=self._process_screenshot, args=(f,), daemon=True
                    ).start()
                    return
        except Exception as e:
            print(f"  Error scanning: {e}")

    def _process_screenshot(self, filepath):
        """Wait for file to finish writing, then analyze."""
        prev_size = -1
        for _ in range(10):
            time.sleep(0.3)
            try:
                curr_size = filepath.stat().st_size
                if curr_size == prev_size and curr_size > 0:
                    break
                prev_size = curr_size
            except OSError:
                return

        self.busy = True
        self._perform_on_main(
            lambda: self._show_panel("Analyzing...", accent_hex="#6666aa")
        )

        try:
            with open(filepath, 'rb') as f:
                img_b64 = base64.standard_b64encode(f.read()).decode()
        except Exception:
            self.busy = False
            self._perform_on_main(
                lambda: self._show_panel("Failed to read screenshot", accent_hex="#cc3333")
            )
            return

        self._ask_ai(img_b64)

    def _perform_on_main(self, func):
        """Schedule a function to run on the main thread."""
        self.delegate._pending_funcs.append(func)
        self.delegate.performSelectorOnMainThread_withObject_waitUntilDone_(
            'runPending:', None, False
        )

    # --- AI Analysis ---

    def _ask_ai(self, image_b64):
        try:
            resp = self.client.chat.completions.create(
                model="gpt-5.2",
                max_completion_tokens=300,
                messages=[{
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/png;base64,{image_b64}",
                            },
                        },
                        {
                            "type": "text",
                            "text": (
                                "This screenshot contains a question. "
                                "Think step by step, then reply with ONLY "
                                "the correct answer letter (e.g. A or B or C or D). "
                                "Nothing else. Just the letter. "
                                "If no question found, reply: ?"
                            ),
                        },
                    ],
                }],
            )
            raw = resp.choices[0].message.content.strip()
            print(f"  Raw AI response: {raw}")
            # Find the last standalone letter A-E (answer is always at the end)
            import re
            matches = re.findall(r'\b([A-Ea-e])\b', raw)
            text = matches[-1].upper() if matches else "?"
            accent = "#00cc66"
            print(f"  Answer: {text}")
        except Exception as e:
            text = f"Error: {str(e)[:40]}"
            accent = "#cc3333"
            print(f"  Full error: {e}")
            print(f"  {text}")
        finally:
            self.busy = False

        self._perform_on_main(lambda: self._show_panel(text, accent))

    # --- Popup Panel ---

    def _hex_to_nscolor(self, hex_str):
        hex_str = hex_str.lstrip('#')
        r = int(hex_str[0:2], 16) / 255.0
        g = int(hex_str[2:4], 16) / 255.0
        b = int(hex_str[4:6], 16) / 255.0
        return NSColor.colorWithCalibratedRed_green_blue_alpha_(r, g, b, 1.0)

    def _show_panel(self, text, accent_hex="#00cc66"):
        print(f"  Showing panel: {text[:50]}")
        self._close_panel()

        visible = NSScreen.mainScreen().visibleFrame()
        win_w, win_h = 40, 40
        x = visible.origin.x + visible.size.width - win_w - 16
        y = visible.origin.y + visible.size.height - win_h - 10

        rect = NSMakeRect(x, y, win_w, win_h)

        # NSWindowStyleMaskNonactivatingPanel (1 << 7) lets the panel
        # appear over fullscreen apps without switching Spaces
        NSNonactivatingPanel = 1 << 7
        panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            rect,
            NSWindowStyleMaskBorderless | NSNonactivatingPanel,
            2,  # NSBackingStoreBuffered
            False,
        )
        panel.setLevel_(NSScreenSaverWindowLevel - 1)
        panel.setHidesOnDeactivate_(False)
        panel.setFloatingPanel_(True)
        panel.setCollectionBehavior_(
            NSWindowCollectionBehaviorCanJoinAllSpaces |
            NSWindowCollectionBehaviorFullScreenAuxiliary
        )
        panel.setOpaque_(False)
        panel.setBackgroundColor_(NSColor.clearColor())
        panel.setAlphaValue_(0.95)
        panel.setHasShadow_(True)

        # Rounded background view
        content_rect = NSMakeRect(0, 0, win_w, win_h)
        bg_view = RoundedView.alloc().initWithFrame_(content_rect)
        bg_view.setColors_((
            self._hex_to_nscolor("#000000"),
            None,
        ))

        # Text label
        label = NSTextField.alloc().initWithFrame_(
            NSMakeRect(0, 2, win_w, win_h - 4)
        )
        label.setStringValue_(text)
        label.setTextColor_(NSColor.whiteColor())
        label.setFont_(NSFont.boldSystemFontOfSize_(22))
        label.setAlignment_(1)  # NSTextAlignmentCenter
        label.setEditable_(False)
        label.setSelectable_(False)
        label.setBezeled_(False)
        label.setDrawsBackground_(False)
        label.setLineBreakMode_(0)

        bg_view.addSubview_(label)
        panel.setContentView_(bg_view)
        panel.orderFrontRegardless()

        panel.setIgnoresMouseEvents_(False)
        self.panel = panel

        self._start_click_monitor()

        if self.close_timer:
            self.close_timer.invalidate()
        self.close_timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            12.0, self.delegate, 'autoClose:', None, False
        )

    def _start_click_monitor(self):
        self._click_monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
            NSLeftMouseDownMask, self._handle_click
        )
        self._local_monitor = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            NSLeftMouseDownMask, self._handle_local_click
        )

    def _handle_click(self, event):
        if self.panel:
            self._close_panel()

    def _handle_local_click(self, event):
        self._close_panel()
        return event

    def _close_panel(self):
        if self._click_monitor:
            NSEvent.removeMonitor_(self._click_monitor)
            self._click_monitor = None
        if self._local_monitor:
            NSEvent.removeMonitor_(self._local_monitor)
            self._local_monitor = None
        if self.close_timer:
            self.close_timer.invalidate()
            self.close_timer = None
        if self.panel:
            self.panel.close()
            self.panel = None


if __name__ == '__main__':
    try:
        QuickAnswer()
    except KeyboardInterrupt:
        pass
