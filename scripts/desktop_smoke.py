#!/usr/bin/env python3
"""Exercise the actual desktop compositor and native input, saving evidence on failure."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import traceback

if sys.platform == "win32":
    # Match Tauri's physical screen coordinates on scaled Windows desktops.
    ctypes.windll.shcore.SetProcessDpiAwareness(2)

import numpy as np
from PIL import ImageGrab

gui = None


def desktop_size():
    if sys.platform == "darwin":
        import Quartz
        bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
        return bounds.size.width, bounds.size.height
    return tuple(gui.size())


def fitting_resize(state, desktop):
    # Keep decorations/taskbar space outside the captured content area.
    native = state['native']
    scale = native['scale'] if sys.platform == 'darwin' else 1
    x, y = native['x'] / scale, native['y'] / scale
    css_x = state['width'] / (native['width'] / scale)
    css_y = state['height'] / (native['height'] / scale)
    width = min(960, int((desktop[0] - x - 48) * css_x))
    height = min(700, int((desktop[1] - y - 48) * css_y))
    if width < 640 or height < 480:
        raise RuntimeError(f'Insufficient visible desktop for resize test: {width}x{height}')
    return width, height


def resize_matches(state, before, width, height):
    # set_size takes logical native dimensions. WKWebView may reserve a title
    # bar inset inside that area; require both the native target and the matching
    # DOM size change, without assuming that the two coordinate spaces coincide.
    native, previous = state['native'], before['native']
    for axis, target in [('width', width), ('height', height)]:
        actual = native[axis] / native['scale']
        old = previous[axis] / previous['scale']
        expected_dom = before[axis] + target - old
        if abs(actual - target) > 2 or abs(state[axis] - expected_dom) > 2:
            return False
    return True


def macos_accessibility_trusted():
    # AXIsProcessTrusted belongs to ApplicationServices, not Quartz.
    services = ctypes.CDLL(
        "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
    )
    trusted = services.AXIsProcessTrusted
    trusted.argtypes = []
    trusted.restype = ctypes.c_bool
    return bool(trusted())


def preflight():
    global gui
    import pyautogui as gui
    gui.PAUSE = 0.1
    size = desktop_size()
    if size[0] < 1024 or size[1] < 768:
        raise RuntimeError(f"Interactive desktop must be at least 1024x768; got {size}")
    if sys.platform == "darwin":
        import Quartz
        if not macos_accessibility_trusted():
            raise RuntimeError("macOS Accessibility permission is missing. Use a logged-in GUI runner and grant it to the runner/Python process.")
        if hasattr(Quartz, "CGPreflightScreenCaptureAccess") and not Quartz.CGPreflightScreenCaptureAccess():
            raise RuntimeError("macOS Screen Recording permission is missing. Grant it to the runner/Python process before running CI.")
    ImageGrab.grab()  # Fail early when no usable desktop/screenshot provider exists.


class Smoke:
    def __init__(self, app, output, args=()):
        self.output = output
        output.mkdir(parents=True, exist_ok=True)
        self.process = None
        self.last_state = None
        self.sequence = 0
        self.completed = []
        for name in ("state.json", "control.json", "result.json"):
            (output / name).unlink(missing_ok=True)
        env = dict(os.environ, BTEXAMPLE_SMOKE_DIR=str(output), RUST_BACKTRACE="1")
        self.log = (output / "app.log").open("w", encoding="utf-8")
        prefix = json.loads(os.environ.get("BTEXAMPLE_LAUNCH_PREFIX", "[]"))
        self.process = subprocess.Popen(prefix + [str(app), *args], env=env, stdout=self.log,
                                        stderr=subprocess.STDOUT, start_new_session=os.name != "nt")

    def state(self):
        if self.process.poll() is not None:
            raise RuntimeError(f"App exited with {self.process.returncode}; see app.log")
        try:
            state = json.loads((self.output / "state.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, PermissionError):
            return None  # A telemetry write may be in progress.
        self.last_state = state
        if state.get("errors"):
            raise AssertionError(f"Webview JavaScript errors: {state['errors']}")
        return state

    def wait(self, predicate, description, timeout=40):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self.state()
            if state and predicate(state):
                return state
            time.sleep(0.2)
        raise AssertionError(f"Timed out: {description}; last state={self.last_state}")

    def desktop_rect(self, state):
        n = state["native"]
        # macOS input APIs use points; Tauri reports physical pixels.
        scale = n["scale"] if sys.platform == "darwin" else 1
        return [n[k] / scale for k in ("x", "y", "width", "height")]

    def capture(self, name, state):
        screen = ImageGrab.grab().convert("RGB")
        desktop_width, desktop_height = desktop_size()
        sx, sy = screen.width / desktop_width, screen.height / desktop_height
        x, y, w, h = self.desktop_rect(state)
        box = (round(x*sx), round(y*sy), round((x+w)*sx), round((y+h)*sy))
        if box[0] < 0 or box[1] < 0 or box[2] > screen.width or box[3] > screen.height:
            raise AssertionError(f"Window is outside the visible desktop: {box}, screen={screen.size}")
        image = screen.crop(box)
        image.save(self.output / f"{name}.png")
        return image

    @staticmethod
    def roi(image, rect, state):
        if not rect or rect["width"] <= 0 or rect["height"] <= 0:
            raise AssertionError("Missing/empty DOM rectangle")
        sx, sy = image.width / state["width"], image.height / state["height"]
        return np.asarray(image.crop((round(rect['x']*sx), round(rect['y']*sy),
                                      round((rect['x']+rect['width'])*sx),
                                      round((rect['y']+rect['height'])*sy)))).astype(np.int16)

    def visible(self, image, state):
        logo = self.roi(image, state["logo"], state)
        r, g, b = logo[..., 0], logo[..., 1], logo[..., 2]
        cyan = (g > 100) & (b > 100) & (g > r*1.35) & (b > r*1.35)
        # Restrict the 3D check to the translucent HTML panel: this verifies
        # scene-through-overlay composition, not merely two separate regions.
        panel = self.roi(image, state["panel"], state)
        r, g, b = panel[..., 0], panel[..., 1], panel[..., 2]
        green = (g > 65) & (g > r*1.2) & (g > b*1.2)
        self.last_pixels = dict(cyan=int(cyan.sum()), green=int(green.sum()))
        return self.last_pixels["cyan"] > 100 and self.last_pixels["green"] > 80, green

    def render_check(self, name):
        deadline = time.monotonic() + 60
        first = None
        while time.monotonic() < deadline:
            state = self.state()
            if not state:
                time.sleep(.3)
                continue
            image = self.capture(name + "-latest", state)
            visible, green = self.visible(image, state)
            if visible:
                ys, xs = np.nonzero(green)
                center = np.array([xs.mean()/green.shape[1], ys.mean()/green.shape[0]])
                if first is None:
                    first = center
                    image.save(self.output / f"{name}-first.png")
                elif np.linalg.norm(center-first) > .025:
                    image.save(self.output / f"{name}-animated.png")
                    return state
            time.sleep(.35)
        raise AssertionError(f"{name}: React logo and animated green cube were not both visible through the panel. Pixel counts: {self.last_pixels}. See screenshots; verify desktop/GPU availability.")

    def click(self, state, target):
        rect = state[target]
        x, y, w, h = self.desktop_rect(state)
        gui.click(x + (rect['x'] + rect['width']/2)*w/state['width'],
                  y + (rect['y'] + rect['height']/2)*h/state['height'])

    def greet(self, value, enter=False):
        state = self.state()
        self.click(state, "input")
        gui.hotkey("command" if sys.platform == "darwin" else "ctrl", "a")
        gui.write(value, interval=.25)
        self.wait(lambda s: s.get('name') == value, "native text entry")
        if enter:
            gui.press("enter")
        else:
            self.click(self.state(), "button")
        expected = f"Hello, {value}! You've been greeted from Rust-Bevy App!"
        state = self.wait(lambda s: expected in s['text'], "greet IPC response")
        # Let the asynchronous Linux snapshot catch up with the DOM.
        time.sleep(1)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            state = self.state()
            image = self.capture(value + "-result", state)
            greeting = self.roi(image, state["greeting"], state)
            if int(np.all(greeting > 210, axis=2).sum()) > 30:
                break
            time.sleep(.3)
        else:
            raise AssertionError("Greeting exists in DOM but is not visible in the desktop screenshot")

    @staticmethod
    def triangle_visible(image):
        pixels = np.asarray(image)
        red = (pixels[..., 0] > 180) & (pixels[..., 1] < 60) & (pixels[..., 2] < 60)
        # At mid-height the shader covers half the window. Near the base it
        # covers almost the full width. Allow some occlusion from the WebView.
        mid = red[image.height // 2]
        base = red[image.height * 9 // 10]
        return 0.30 < mid.mean() < 0.70 and base.mean() > 0.70 and base.mean() > mid.mean()

    def check_triangle(self):
        # This check runs on the dedicated Linux Xvfb desktop.
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            self.state()  # Also checks for early process exit.
            info = subprocess.run(["xwininfo", "-name", "Tauri + React + Bevy Example"],
                                  capture_output=True, text=True)
            if info.returncode:
                time.sleep(0.3)
                continue
            geometry = re.search(r"Absolute upper-left X:\s*(-?\d+).*?"
                                 r"Absolute upper-left Y:\s*(-?\d+).*?"
                                 r"Width:\s*(\d+).*?Height:\s*(\d+)", info.stdout, re.S)
            if not geometry:
                raise RuntimeError(f"Could not read X11 window bounds: {info.stdout}")
            x, y, width, height = map(int, geometry.groups())
            image = ImageGrab.grab(bbox=(x, y, x + width, y + height)).convert("RGB")
            if self.triangle_visible(image):
                image.save(self.output / "triangle.png")
                self.completed.append("standalone wgpu red triangle")
                self.result("passed")
                return
            time.sleep(0.3)
        raise AssertionError("The standalone renderer did not display its red triangle")

    def run(self):
        state = self.wait(lambda s: 'Welcome to Tauri + React + Bevy' in s['text'] and
                          re.search(r'FPS:\s*[1-9][0-9]*', s['text']), "React + frame loop startup", 180)
        start_sequence = state['sequence']
        self.render_check("initial")
        self.completed += ["native desktop composition", "3D animation"]
        self.greet("ci-click")
        self.completed += ["native typing", "mouse submit + IPC"]
        self.greet("ci-enter", enter=True)
        self.completed.append("Enter submit + IPC")
        self.sequence += 1
        before_resize = self.state()
        width, height = fitting_resize(before_resize, desktop_size())
        (self.output / "control.json").write_text(json.dumps({"sequence": self.sequence, "width": width, "height": height}), encoding="utf-8")
        self.wait(lambda s: resize_matches(s, before_resize, width, height), "native window and DOM resize")
        self.render_check("resized")
        self.greet("ci-resized")
        self.completed.append("resize + rendering + input")
        self.wait(lambda s: s['sequence'] > start_sequence + 3, "continued telemetry")
        self.result("passed")

    def result(self, status, error=None):
        (self.output / 'result.json').write_text(json.dumps({
            'status': status, 'platform': sys.platform, 'error': error,
            'completed_checks': self.completed,
            'last_state': self.last_state,
        }, indent=2), encoding='utf-8')

    def close(self):
        if self.process and self.process.poll() is None:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(self.process.pid), '/T', '/F'], check=False)
            else:
                os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                if os.name != 'nt':
                    os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=5)
        self.log.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--app', required=True, type=Path)
    parser.add_argument('--output', type=Path, default=Path('artifacts/desktop-smoke'))
    parser.add_argument('--wgpu', action='store_true', help='Check the standalone triangle on an isolated Linux desktop')
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    smoke = None
    try:
        preflight()
        smoke = Smoke(args.app.resolve(), output, ["--use-wgpu"] if args.wgpu else [])
        if args.wgpu:
            smoke.check_triangle()
        else:
            smoke.run()
        print("PASS:", ", ".join(smoke.completed))
    except Exception as error:
        (output / 'failure.txt').write_text(traceback.format_exc(), encoding='utf-8')
        try:
            ImageGrab.grab().save(output / 'failure-desktop.png')
        except Exception:
            pass
        if smoke:
            smoke.result('failed', str(error))
            if sys.platform == 'darwin' and smoke.process.poll() is None:
                try:
                    subprocess.run(['/usr/bin/sample', str(smoke.process.pid), '2', '1',
                                    '-file', str(output / 'process-sample.txt')],
                                   timeout=15, check=False, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        raise
    finally:
        if smoke:
            smoke.close()


if __name__ == '__main__':
    main()
