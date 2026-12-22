"""Take a picture of the user's screen.

Stdlib only. It uses the screenshot program the system already has:
macOS: screencapture. Windows: PowerShell with System.Drawing.
Linux: grim (Wayland, Hyprland), gnome-screenshot, spectacle, scrot or ImageMagick's import (X11).
"""
import os
import shutil
import subprocess
import sys
import tempfile

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
TIMEOUT = 20

_WIN_SCRIPT = (
    "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
    "$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds; "
    "$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height; "
    "$g = [System.Drawing.Graphics]::FromImage($bmp); "
    "$g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size); "
    "$bmp.Save($env:SHOT_PATH, [System.Drawing.Imaging.ImageFormat]::Png); "
    "$g.Dispose(); $bmp.Dispose()"
)


class ScreenError(RuntimeError):
    pass


def _candidates(path):
    """(program, argv, extra environment) in the order to try them."""
    if os.name == "nt":
        return [("powershell", ["powershell", "-NoProfile", "-NonInteractive", "-Command", _WIN_SCRIPT],
                 {"SHOT_PATH": path})]
    if sys.platform == "darwin":
        return [("screencapture", ["screencapture", "-x", "-t", "png", path], {})]
    wayland = bool(os.environ.get("WAYLAND_DISPLAY")) or \
        os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
    if wayland:
        return [
            ("grim", ["grim", path], {}),
            ("spectacle", ["spectacle", "-b", "-n", "-o", path], {}),
            ("gnome-screenshot", ["gnome-screenshot", "-f", path], {}),
        ]
    return [
        ("scrot", ["scrot", "-o", path], {}),
        ("gnome-screenshot", ["gnome-screenshot", "-f", path], {}),
        ("spectacle", ["spectacle", "-b", "-n", "-o", path], {}),
        ("import", ["import", "-window", "root", path], {}),
        ("grim", ["grim", path], {}),
    ]


def capture_png() -> bytes:
    """Return the primary screen as PNG bytes. Raises ScreenError with a reason it can show."""
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    tried = []
    try:
        for name, argv, extra in _candidates(path):
            if shutil.which(argv[0]) is None:
                continue
            tried.append(name)
            try:
                os.unlink(path)     # a stale/empty file must not look like a capture
            except OSError:
                pass
            try:
                r = subprocess.run(argv, capture_output=True, timeout=TIMEOUT,
                                   stdin=subprocess.DEVNULL,
                                   env={**os.environ, **extra})
            except (OSError, subprocess.TimeoutExpired):
                continue
            try:
                if os.path.getsize(path) > 64 * 1024 * 1024:
                    data = b""
                else:
                    with open(path, "rb") as f:
                        data = f.read()
            except OSError:
                data = b""
            if r.returncode == 0 and data.startswith(PNG_MAGIC) and len(data) > 24:
                # IHDR width/height must be non-zero
                import struct
                w, h = struct.unpack(">II", data[16:24])
                if w and h:
                    return data
            try:
                os.unlink(path)
            except OSError:
                pass
        if not tried:
            raise ScreenError(
                "no screenshot program found. On Linux install grim (Wayland or Hyprland), "
                "scrot or gnome-screenshot (X11). macOS and Windows need nothing extra.")
        hint = (" On macOS, allow screen recording for the app that runs the server."
                if sys.platform == "darwin" else "")
        raise ScreenError("the screen could not be captured with " + ", ".join(tried) + "." + hint)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
