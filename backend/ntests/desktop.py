"""The desktop app: the screens in a window (pywebview, on Edge WebView2 as Tauri was), the backend serving them on 127.0.0.1,
a tray icon that keeps runs going with the window hidden, and desktop notifications when a run ends unseen.

    python -m ntests.desktop          the built screens (apps/desktop/dist; `pnpm build` makes them)
    python -m ntests.desktop --dev    the screens from Vite (`pnpm dev`), with live reload

Started as `pythonw -m ntests.desktop` (no console window), it is nothing but Python and its packages: no program built on
this machine, so Windows Smart App Control has nothing to refuse."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

import webview

from ntests import account, paths, runner
from ntests.runner import Ended
from ntests.server import Backend
from ntests.store import Store

ASSETS = Path(__file__).resolve().parent / 'assets'
SCREENS = Path(__file__).resolve().parents[2] / 'apps' / 'desktop' / 'dist'
VITE = 'http://localhost:1420'
TEXT_FILES = ('json', 'md', 'txt', 'log')  # all the screens save or open
WINDOW = {'width': 1280, 'height': 760}


def _desktop_area() -> tuple[int, int, int, int] | None:
    """Left, top, width and height of all the screens together, or None where Windows can't say."""
    if sys.platform != 'win32':
        return None
    try:
        import ctypes
        metric = ctypes.windll.user32.GetSystemMetrics
        return metric(76), metric(77), metric(78), metric(79)  # SM_XVIRTUALSCREEN, Y, CX, CY
    except (AttributeError, OSError):
        return None


def on_screen(place: dict, area: tuple[int, int, int, int] | None) -> dict:
    """The saved place, without its position when that would put the title bar out of sight (a screen unplugged, or a
    place saved while minimized); with no position the window opens centred."""
    if 'x' not in place or 'y' not in place:
        return {k: v for k, v in place.items() if k in ('width', 'height')}
    left, top, width, height = area or (0, 0, 1 << 15, 1 << 15)
    x, y = place['x'], place['y']
    if left - 100 <= x <= left + width - 200 and top <= y <= top + height - 60:
        return place
    return {k: v for k, v in place.items() if k in ('width', 'height')}


def _lock_file() -> Path:
    return paths.data_dir() / 'desktop.json'


def _show_running_copy() -> bool:
    """A second copy would show a second, stale picture of the same runs: brings the first one forward instead. True if one answered."""
    try:
        running = json.loads(_lock_file().read_text(encoding='utf-8'))
        request = urllib.request.Request(f"http://127.0.0.1:{running['port']}/api/show_window", data=b'{}', method='POST',
                                         headers={'X-Ntests': running['token'], 'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status == 200
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _running_runs() -> int:
    store = Store.open_default()
    try:
        return len(store.running())
    finally:
        store.close()


def _reveal(path: str) -> None:
    """Shows a file or folder in the system's file manager."""
    if sys.platform == 'win32':
        subprocess.Popen(['explorer', f'/select,{os.path.normpath(path)}'])
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', '-R', path])
    else:
        subprocess.Popen(['xdg-open', str(Path(path).parent)])


class App:
    """The window, the tray and the backend, and what the screens may ask of them (`Bridge`)."""

    def __init__(self, dev: bool):
        self.backend = Backend(0, allowed=[VITE] if dev else [], screens=None if dev else SCREENS,
                               extra={'show_window': lambda _: self.show()})
        self.backend.listeners.append(self._ended)
        self.page = VITE if dev else self.backend.url
        self.hidden = self.minimized = self.maximized = self.quitting = False
        self.place: dict[str, Any] = dict(WINDOW, **self._saved_place())
        self.window: Any = None  # made in open(), before anything uses it
        self.tray = None

    # --- the window -------------------------------------------------------------------------------------------------

    def _saved_place(self) -> dict:
        try:
            saved = json.loads((paths.data_dir() / 'window.json').read_text(encoding='utf-8'))
            return on_screen({k: int(v) for k, v in saved.items() if k in ('width', 'height', 'x', 'y')}, _desktop_area())
        except (OSError, ValueError, TypeError, AttributeError):
            return {}

    def _keep_place(self) -> None:
        with contextlib.suppress(OSError):
            (paths.data_dir() / 'window.json').write_text(json.dumps(self.place), encoding='utf-8')

    def open(self) -> None:
        link = f'{self.page}/?ntests_token={self.backend.token}&ntests_url={self.backend.url}&ntests_desktop=1'
        # No Windows title bar: the screens draw one bar with the search and their own minimise, maximise and close
        webview.settings['DRAG_REGION_DIRECT_TARGET_ONLY'] = True  # only the bar's empty parts drag, never its buttons
        self.window = webview.create_window('ntests', link, js_api=Bridge(self), min_size=(1100, 680), background_color='#1F1F1F',
                                            text_select=True, frameless=True, easy_drag=False, **self.place)
        events = self.window.events
        events.closing += self._closing
        events.minimized += lambda: setattr(self, 'minimized', True)
        events.restored += lambda: setattr(self, 'minimized', False)
        events.resized += lambda width, height: self.place.update(width=width, height=height)
        # A minimized window reports a place far off screen (-32000, scaled): kept, the next start would open out of sight
        events.moved += lambda x, y: None if self.minimized or x <= -10000 or y <= -10000 else self.place.update(x=x, y=y)

    def _closing(self):
        """Closing while agents run would leave them running unseen: the screens ask whether to stop them or keep them going
        in the tray. False keeps the window open."""
        if self.quitting:
            return True
        running = _running_runs()
        if not running:
            self.quit(stop_runs=False)
            return True
        # Told from another thread: the window's own thread is busy closing and would wait on itself
        threading.Thread(target=lambda: self.window.evaluate_js(
            f"window.dispatchEvent(new CustomEvent('ntests-close-requested', {{detail: {running}}}))"), daemon=True).start()
        return False

    def show(self) -> None:
        self.hidden = False
        self.window.show()
        self.window.restore()

    def hide(self) -> None:
        self.hidden = True
        self.window.hide()

    def quit(self, stop_runs: bool) -> None:
        """Quits, stopping runs first when asked; otherwise they would go on with no window to show them."""
        if self.quitting:
            return
        self.quitting = True
        if stop_runs:
            store = Store.open_default()
            try:
                for run in store.running():
                    runner.stop(store, run.id)
            finally:
                store.close()
        self._keep_place()
        _lock_file().unlink(missing_ok=True)
        if self.tray is not None:
            self.tray.stop()
        self.window.destroy()

    # --- the tray and notifications -----------------------------------------------------------------------------------

    def start_tray(self) -> None:
        try:
            import pystray
            from PIL import Image
        except ImportError:
            return  # no tray: the window still works, and closing it with runs going asks first
        menu = pystray.Menu(pystray.MenuItem('Show ntests', lambda: self.show(), default=True),
                            pystray.MenuItem('Quit and stop runs', lambda: self.quit(stop_runs=True)))
        self.tray = pystray.Icon('ntests', Image.open(ASSETS / '32x32.png'), 'ntests', menu)
        self.tray.run_detached()

    def _ended(self, update) -> None:
        """The run's notification on the desktop too, when the window isn't in sight, as runs take minutes."""
        if not isinstance(update, Ended) or not (self.hidden or self.minimized):
            return
        store = Store.open_default()
        try:
            note = next((n for n in store.notifications(5) if n.run_id == update.run.id), None)
        finally:
            store.close()
        if note is None or sys.platform != 'win32':
            return
        try:
            from winotify import Notification
            Notification(app_id='ntests', title=note.title, msg=note.body, icon=str(ASSETS / '128x128.png')).show()
        except Exception:
            pass

    # --- running ------------------------------------------------------------------------------------------------------

    def run(self) -> None:
        # Runs left as running by a closed or crashed app are marked, so the history never shows a run that isn't going on
        store = Store.open_default()
        try:
            runner.recover(store)
        finally:
            store.close()
        self.backend.start()  # scheduled plans start while the app is open, in the tray too
        account.start_background()  # heartbeat and licence check, only once signed in to an ntests server
        _lock_file().write_text(json.dumps({'pid': os.getpid(), 'port': self.backend.port, 'token': self.backend.token}), encoding='utf-8')
        self.open()
        self.start_tray()
        try:
            webview.start(private_mode=False, storage_path=str(paths.data_dir() / 'webview'), icon=str(ASSETS / 'icon.ico'))
        finally:
            _lock_file().unlink(missing_ok=True)
            if self.tray is not None:
                self.tray.stop()


class Bridge:
    """What the screens may ask of the window (`window.pywebview.api` in apps/desktop/src/api/client.ts). Only these methods are
    offered; what they hold is private, so the page can't reach it."""

    def __init__(self, app: App):
        self._app = app
        self._restore_to: tuple[int, int, int, int] | None = None

    def quit(self, stop_runs: bool) -> None:
        self._app.quit(bool(stop_runs))

    def hide_to_tray(self) -> None:
        """Keeps the app and its runs going with the window hidden; the tray icon brings it back."""
        self._app.hide()

    # --- the window's own bar: it has no Windows title bar -------------------------------------------------------

    def minimize(self) -> None:
        self._app.window.minimize()

    def toggle_maximize(self) -> bool:
        """Fills the screen it is on, above the taskbar, or goes back to where it was; True when it ends up filling it. Done
        here as a window with no frame maximised by Windows would cover the taskbar."""
        assert sys.platform == 'win32'  # the frameless window's own buttons: Windows only
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        hwnd = self._app.window.native.Handle.ToInt32()
        if self._app.maximized and self._restore_to:
            user32.SetWindowPos(hwnd, None, *self._restore_to, 0x0004)
            self._app.maximized = False
            return False
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        self._restore_to = (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)

        class MonitorInfo(ctypes.Structure):
            _fields_ = [('cbSize', wintypes.DWORD), ('rcMonitor', wintypes.RECT), ('rcWork', wintypes.RECT), ('dwFlags', wintypes.DWORD)]

        user32.MonitorFromWindow.restype = wintypes.HMONITOR  # a handle: 64 bits, not the default int
        user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MonitorInfo))
        info = MonitorInfo(cbSize=ctypes.sizeof(MonitorInfo))
        user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(info))  # MONITOR_DEFAULTTONEAREST
        work = info.rcWork
        user32.SetWindowPos(hwnd, None, work.left, work.top, work.right - work.left, work.bottom - work.top, 0x0004)
        self._app.maximized = True
        return True

    def close(self) -> None:
        """The close button: the same as Windows' own, which asks first while runs go on."""
        self._app._closing()

    def bounds(self) -> dict:
        """Where the window is and its size, in the screens' pixels, for resizing it from its edges."""
        assert sys.platform == 'win32'  # the frameless window's own buttons: Windows only
        import ctypes
        from ctypes import wintypes
        form = self._app.window.native
        scale = getattr(form, '_scale', 1) or 1
        rect = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(form.Handle.ToInt32(), ctypes.byref(rect))
        return {'x': rect.left / scale, 'y': rect.top / scale, 'width': (rect.right - rect.left) / scale,
                'height': (rect.bottom - rect.top) / scale, 'maximized': self._app.maximized}

    def set_bounds(self, x: float, y: float, width: float, height: float) -> None:
        """Moves and sizes the window in one step, never below its smallest size."""
        assert sys.platform == 'win32'  # the frameless window's own buttons: Windows only
        import ctypes
        form = self._app.window.native
        scale = getattr(form, '_scale', 1) or 1
        width, height = max(float(width), 1100), max(float(height), 680)
        ctypes.windll.user32.SetWindowPos(form.Handle.ToInt32(), None, int(float(x) * scale), int(float(y) * scale),
                                          int(width * scale), int(height * scale), 0x0004 | 0x0010)  # no z-order change, no activate

    def save_text(self, name: str, text: str) -> str | None:
        """Saves text where the user picks; returns where, or None if cancelled."""
        ending = name.rsplit('.', 1)[-1].lower() if '.' in name else 'txt'
        chosen = self._app.window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name, file_types=(f'File (*.{ending})',))
        path = chosen[0] if isinstance(chosen, (list, tuple)) else chosen
        if not path:
            return None
        path = str(path)
        if Path(path).suffix.lower().lstrip('.') not in TEXT_FILES:
            raise ValueError(f"Only {', '.join(TEXT_FILES)} files")
        Path(path).write_text(text, encoding='utf-8')
        return str(path)

    def open_json(self) -> str | None:
        """A JSON file the user picks, as text, up to 5 MB, or None if cancelled."""
        chosen = self._app.window.create_file_dialog(webview.FileDialog.OPEN, file_types=('ntests projects (*.json)',))
        if not chosen:
            return None
        path = Path(chosen[0])
        if path.suffix.lower() != '.json' or path.stat().st_size > 5 * 1024 * 1024:
            raise ValueError('Pick a projects file (.json) up to 5 MB.')
        return path.read_text(encoding='utf-8')

    def open_folder(self, path: str) -> None:
        if Path(path).exists():
            _reveal(path)

    def open_url(self, url: str) -> None:
        """Opens an http(s) address in the user's browser; anything else is ignored, as addresses can come from sites under test."""
        if isinstance(url, str) and url.lower().startswith(('http://', 'https://')):
            webbrowser.open(url)


def main(argv: list[str] | None = None) -> int:
    a = argparse.ArgumentParser(prog='python -m ntests.desktop', description='The ntests desktop app')
    a.add_argument('--dev', action='store_true', help=f'Show the screens from Vite ({VITE}, started by pnpm dev) instead of the built ones')
    args = a.parse_args(argv)
    paths.data_dir().mkdir(parents=True, exist_ok=True)
    if _show_running_copy():
        return 0
    if not args.dev and not (SCREENS / 'index.html').is_file():
        print(f'No built screens in {SCREENS}. Build them with: pnpm --dir apps/desktop build, or start with --dev.', file=sys.stderr)
        return 1
    App(args.dev).run()
    return 0


if __name__ == '__main__':
    sys.exit(main())
