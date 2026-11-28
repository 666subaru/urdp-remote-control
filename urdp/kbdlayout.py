"""The local keyboard layout, as a Windows keyboard layout id.

FreeRDP finds the layout to announce in the X server's ``_XKB_RULES_NAMES``.
Under Wayland the X11 client runs on Xwayland, which always reports
``evdev, pc105, us`` there whatever the desktop uses, so the remote session
switched to English (United States).  "Automatic" therefore asks the desktop
itself here (KDE, GNOME, systemd-localed, in that order) and passes the
answer on with ``/kbd:layout:``.  Under X11 FreeRDP's own detection works and
nothing is passed.
"""

from __future__ import annotations

import configparser
import os
import re
import subprocess
from pathlib import Path

#: XKB layout, or "layout(variant)", -> Windows keyboard layout id (KLID).
#: A variant not listed uses its layout's id, except for the families below
#: whose keys sit elsewhere; for those nothing is passed.
KLIDS = {
    "us": "0x00000409", "us(intl)": "0x00020409", "us(alt-intl)": "0x00020409",
    "us(dvorak)": "0x00010409",
    "gb": "0x00000809", "ie": "0x00001809",
    "tr": "0x0000041F", "tr(f)": "0x0001041F",
    "de": "0x00000407", "at": "0x00000407",
    "ch": "0x00000807", "ch(fr)": "0x0000100C",
    "fr": "0x0000040C", "be": "0x0000080C",
    "ca": "0x00001009", "ca(multix)": "0x00011009",
    "es": "0x0000040A", "latam": "0x0000080A",
    "it": "0x00000410", "pt": "0x00000816", "br": "0x00000416",
    "nl": "0x00000413",
    "se": "0x0000041D", "no": "0x00000414", "dk": "0x00000406",
    "fi": "0x0000040B", "is": "0x0000040F",
    "ee": "0x00000425", "lv": "0x00000426", "lt": "0x00010427",
    "pl": "0x00000415", "cz": "0x00000405", "sk": "0x0000041B",
    "hu": "0x0000040E", "si": "0x00000424", "hr": "0x0000041A",
    "rs": "0x00000C1A", "rs(latin)": "0x0000081A",
    "ro": "0x00010418", "bg": "0x00000402", "mk": "0x0000042F",
    "al": "0x0000041C",
    "gr": "0x00000408", "ru": "0x00000419", "ua": "0x00000422",
    "by": "0x00000423", "kz": "0x0000043F", "az": "0x0000042C",
    "ge": "0x00000437",
    "il": "0x0000040D", "ara": "0x00000401", "ir": "0x00000429",
    "th": "0x0000041E", "vn": "0x0000042A",
    "jp": "0x00000411", "kr": "0x00000412",
    "cn": "0x00000804", "tw": "0x00000404",
}
_MOVED_KEYS = ("dvorak", "colemak", "workman", "bepo", "neo")


def klid(layout: str, variant: str = "") -> str:
    """The id for an XKB layout and variant, or "" when unknown."""
    layout, variant = layout.strip().lower(), variant.strip().lower()
    if variant:
        exact = KLIDS.get(f"{layout}({variant})")
        if exact:
            return exact
        if any(word in variant for word in _MOVED_KEYS):
            return ""
    return KLIDS.get(layout, "")


def _run(arguments: list[str]) -> str:
    try:
        result = subprocess.run(arguments, capture_output=True, text=True,
                                timeout=1)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout if result.returncode == 0 else ""


def _first(value: str) -> str:
    return value.split(",")[0].strip()


def _locale1() -> tuple[str, str]:
    """systemd-localed's X11 layout and variant (the first of each)."""
    found = []
    for name in ("X11Layout", "X11Variant"):
        out = _run(["busctl", "--system", "get-property",
                    "org.freedesktop.locale1", "/org/freedesktop/locale1",
                    "org.freedesktop.locale1", name])
        match = re.match(r's "(.*)"', out.strip())
        found.append(_first(match.group(1)) if match else "")
    return found[0], found[1]


def _kxkbrc() -> tuple[list[str], list[str]]:
    """KDE's own layout and variant lists, when it is told to use them."""
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(Path(base) / "kxkbrc", encoding="utf-8")
    except (OSError, configparser.Error):
        return [], []
    if not parser.has_section("Layout"):
        return [], []
    group = parser["Layout"]
    if group.get("Use", "false").strip().lower() != "true":
        return [], []
    split = lambda key: [v.strip() for v in group.get(key, "").split(",")]  # noqa: E731
    return split("LayoutList"), split("VariantList")


def _kde() -> tuple[str, str]:
    """The layout KDE has active now, with its variant when known."""
    listing = _run(["busctl", "--user", "call", "org.kde.keyboard", "/Layouts",
                    "org.kde.KeyboardLayouts", "getLayoutsList"])
    layouts = re.findall(r'"([^"]*)" "[^"]*" "[^"]*"', listing)
    if not layouts:
        return "", ""
    index = re.search(r"u (\d+)", _run(
        ["busctl", "--user", "call", "org.kde.keyboard", "/Layouts",
         "org.kde.KeyboardLayouts", "getLayout"]))
    pick = int(index.group(1)) if index else 0
    layout = layouts[pick] if pick < len(layouts) else layouts[0]
    # The list carries no variant: KDE's settings do, or, without them,
    # the system's (which is where KDE took the layout from).
    names, variants = _kxkbrc()
    if pick < len(names) and names[pick] == layout:
        return layout, variants[pick] if pick < len(variants) else ""
    system, variant = _locale1()
    return layout, variant if system == layout else ""


def _gnome() -> tuple[str, str]:
    for key in ("mru-sources", "sources"):
        out = _run(["gsettings", "get", "org.gnome.desktop.input-sources", key])
        match = re.search(r"\('xkb', '([^']+)'\)", out)
        if match:
            layout, _, variant = match.group(1).partition("+")
            return layout, variant
    return "", ""


def detect_xkb() -> tuple[str, str]:
    """(layout, variant) the desktop types with, or ("", "")."""
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
    order = []
    if "KDE" in desktop:
        order.append(_kde)
    if "GNOME" in desktop:
        order.append(_gnome)
    order.append(_locale1)
    for source in order:
        layout, variant = source()
        if layout:
            return layout, variant
    env = os.environ.get("XKB_DEFAULT_LAYOUT", "")
    if env:
        return _first(env), _first(os.environ.get("XKB_DEFAULT_VARIANT", ""))
    return "", ""


def needed() -> bool:
    """FreeRDP cannot see the layout itself: a Wayland session."""
    return bool(os.environ.get("WAYLAND_DISPLAY")
                or os.environ.get("XDG_SESSION_TYPE") == "wayland")


def detect() -> str:
    """The id "Automatic" should pass, or "" to leave it to FreeRDP."""
    if not needed():
        return ""
    return klid(*detect_xkb())
