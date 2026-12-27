# URDP Remote Control

A Linux front-end for Windows Remote Desktop, laid out like `mstsc.exe` — the
same five tabs, the same options, a dark theme. FreeRDP does the actual work.

The reason it exists is **multi-monitor**: mstsc's "Use all my monitors for the
remote session" is here too, and you can pick which monitors to hand over.
Windows genuinely sees two monitors — taskbar on both, maximize fills one
screen, `Win+Shift+Arrow` moves a window across.

🇹🇷 [Türkçe README](README.tr.md)

## Screenshots

| General | Display |
|---|---|
| ![General](docs/general.png) | ![Display](docs/display.png) |

| Local Resources | Experience | Advanced |
|---|---|---|
| ![Local Resources](docs/local.png) | ![Experience](docs/experience.png) | ![Advanced](docs/advanced.png) |

![Credentials](docs/credentials.png)

## Requirements

This program does not speak RDP itself — **it is a front-end that runs
FreeRDP.** Without FreeRDP it can do nothing, so that is the first requirement.

| Package | Why | Required |
|---|---|---|
| **FreeRDP 3** (`xfreerdp3`) | Makes the actual connection | **Yes** |
| **PyQt6** | The interface | **Yes** |
| A C compiler (`gcc` or `clang`) | Builds a small library of fixes for FreeRDP on first use: several monitors with fractional scaling, large files copied to Windows and, before FreeRDP 3.33, files copied on Windows | No, but these need it (the AppImage has the library built) |
| `libsecret` (`secret-tool`) | Stores passwords in KDE Wallet / GNOME Keyring | No, but password saving needs it |
| `krfb` (`krfb-virtualmonitor`) | Second screen (KDE Plasma Wayland only) | No |
| `pactl`, `parec` (`libpulse` / `pipewire-pulse`) | Second screen sound | No |
| GStreamer (`gst-launch-1.0`, PipeWire plugin; VA-API plugins optional) | Second screen fast picture | No |
| `openssl`, `pacat` | Second screen HTTPS and microphone | No |
| GStreamer JPEG plugins; `v4l2loopback` optional | Second screen camera | No |
| `adb` (`android-tools`) | Second screen over a USB cable | No |

FreeRDP **3** is required. FreeRDP 2 spells many options differently
(`/cert-tofu`, `/monitor-list`); if an older version is found, the application
says so in the status bar.

```bash
# Arch / CachyOS / Manjaro
sudo pacman -S freerdp python-pyqt6 libsecret

# Debian 13+ / Ubuntu 24.04+
sudo apt install freerdp3-x11 python3-pyqt6 libsecret-tools

# Fedora
sudo dnf install freerdp python3-pyqt6 libsecret

# openSUSE
sudo zypper install freerdp3 python313-PyQt6 libsecret-tools
```

Check it landed:

```bash
xfreerdp3 /version
```

It must print `3.x`. If it does not, your distribution has no FreeRDP 3 package
— that is the case on older Debian/Ubuntu releases. The Flatpak build
(`flatpak install flathub com.freerdp.FreeRDP`) works, but then you need a
wrapper named `xfreerdp3` somewhere on your `PATH`.

If FreeRDP 3 is missing when the application starts, it names the packages for
your distribution (Arch, Debian/Ubuntu, Fedora, openSUSE families) and offers to
install them. **Install** runs the package manager through `pkexec`, which asks
for your password itself; nothing is installed without that click.

## Install

### AppImage

Download `URDP-Remote-Control-x86_64.AppImage` from the
[Releases](https://github.com/666subaru/urdp-remote-control/releases) page, then:

```bash
chmod +x URDP-Remote-Control-x86_64.AppImage
./URDP-Remote-Control-x86_64.AppImage
```

It carries Python, PyQt6 and the fixes for FreeRDP, so no compiler is needed.
FreeRDP is **not** inside: it handles everything a remote server sends and gets
security updates often, so it stays a system package that your distribution
keeps patched. If it is missing, the application offers to install it (see
above).

### From the repository

From inside the repository:

```bash
./install.sh
```

That creates a `~/.local/bin/urdp` symlink and an application-menu entry. No
root, nothing written outside `$HOME`. To uninstall, delete those two files.

To try it without installing:

```bash
./bin/urdp
```

## Use

1. On the **General** tab, enter the computer name and user name.
2. On the **Display** tab, tick "Use all my monitors for the remote session".
3. **Connect**.

`Ctrl+Alt+Enter` leaves full screen.

### Languages

37 languages, matching the display languages Windows itself ships:

`en` English · `da` Dansk · `de` Deutsch · `et` Eesti · `es` Español · `fr` Français · `hr` Hrvatski · `id` Indonesia · `it` Italiano · `lv` Latviešu · `lt` Lietuvių · `hu` Magyar · `nl` Nederlands · `nb` Norsk bokmål · `pl` Polski · `pt` Português · `pt_BR` Português (Brasil) · `ro` Română · `sk` Slovenčina · `sl` Slovenščina · `sr` Srpski · `fi` Suomi · `sv` Svenska · `vi` Tiếng Việt · `tr` Türkçe · `cs` Čeština · `el` Ελληνικά · `bg` Български · `ru` Русский · `uk` Українська · `he` עברית · `ar` العربية · `th` ไทย · `ja` 日本語 · `zh_CN` 简体中文 · `zh_TW` 繁體中文 · `ko` 한국어

The picker sits in the bottom-left corner; the choice is remembered. On first
run the language is taken from your environment (`LANG`), and a locale with a
region (`pt_BR`, `zh_CN`) wins over the bare language when both exist. Arabic
and Hebrew mirror the whole interface, not just the text.

![Display tab in Turkish](docs/display-tr.png)

> **Translations are machine-generated and have not been reviewed by native
> speakers.** Corrections are very welcome — open an issue or a pull request.
> A wrong word costs one line in one JSON file.

Adding a language is a single file: copy the key set from `keys.json`, translate
the values, save it as `urdp/locale/<code>.json`. No code changes, no build step.
`python3 -m unittest discover -s tests` then checks that your file matches the
strings in the source and that every `{placeholder}` survived.

### The tabs

| Tab | Contents |
|---|---|
| **General** | Address, port, user, domain, password, profile save/open |
| **Display** | Resolution slider, multi-monitor, monitor picker, colour depth, 100/140/180% scaling, connection bar |
| **Local Resources** | Audio direction and backend, microphone, keyboard hook and layout, printers, clipboard, smart cards, serial/parallel ports, USB, folder redirection |
| **Experience** | Connection-speed preset and its six visual effects, graphics pipeline (AVC444/AVC420/RFX), caching, compression, auto-reconnect |
| **Advanced** | Certificate policy, security layer (NLA/TLS/RDP), RD Gateway, admin/restricted-admin session, RemoteApp, timeout, extra FreeRDP options |

### Compared with mstsc

Every option from mstsc's five tabs has a counterpart. On top of that:

- Pick individual monitors (`/monitors:`)
- Choose the FreeRDP graphics codec, and see which codecs the installed FreeRDP
  build actually supports
- HiDPI scaling
- As many redirected folders as you like
- **Show Command** prints the generated `xfreerdp3` command line, ready to paste
  into a script (URDP itself also preloads its fixes for FreeRDP, see
  [Known limits](#known-limits))
- **Test** resolves the address and probes port 3389 before you connect

The one thing with no counterpart is mstsc's "Use a web account to sign in to
the remote computer"; FreeRDP's Entra ID flow works differently.

## Second screen — a tablet or phone as an extra monitor

On KDE Plasma (Wayland), **Second Screen** in the bottom bar turns a tablet or
phone on the same network into another monitor of this computer — windows
move onto it like onto any screen, and touch and pen work as the mouse. The
tablet needs only its browser: scan the QR code with its camera, or open the
address and type the code.

How it works: `krfb-virtualmonitor` (from the `krfb` package) asks KWin for a
virtual screen and streams it over VNC on a random local port. URDP serves a
page built on [noVNC](https://github.com/novnc/noVNC) and bridges the page's
WebSocket to that VNC server, so only **one port** (default 1701) has to be
reachable from the network.

- **Size.** "Match the tablet (sharp)" sizes the screen to the tablet's real
  pixels and scales it like the tablet does (a 2960 × 1848 tablet becomes a
  1480 × 924 screen at 2×); "lighter" skips the scaling and sends a quarter of the pixels on such a tablet. Rotating
  the tablet re-sizes the screen.
- **Position.** Right, left, above or below the existing screens.
- **USB cable.** Where the Wi-Fi is poor, or there is none, an Android tablet
  can use the cable. Turn on *USB debugging* in the tablet's developer
  options, plug it in, and choose **Connect by USB Cable** while sharing
  runs: `adb reverse` makes the tablet's own `localhost:1701` lead to this
  computer, and URDP opens the page in the tablet's browser. Once that has
  worked, plugging the tablet in is enough. On a tablet with several users
  only the main one has developer options; turn it on and allow this computer
  there once, and it holds for all of them. Nothing more is opened on the
  network, and the page asks for the code as always. A computer that may
  debug a tablet can do nearly anything on it, so allow only your own.
- **Touch and pen.** When `/dev/uinput` is writable (logind grants it to the
  desktop user on most systems), URDP creates virtual input devices for the
  tablet screen. **Input** chooses how they behave: *as a mouse* (default;
  pen tip = left button, side button = right, hover moves the cursor; a
  finger taps and drags, two fingers scroll or right-click) works in every
  program, including Chrome, whose Wayland pen support is poor; *as touch
  and pen* gives KDE a real touchscreen (its own gestures) and a real pen
  with pressure, tilt, hover and eraser, for drawing programs.
  A physical keyboard on the tablet types with the computer's own layout;
  the ⌨ button opens the on-screen keyboard, whose text is typed key by
  key using that layout (xkbcommon).
  `krfb-virtualmonitor` itself drops VNC input, so without uinput the tablet
  is view-only.
- **Picture.** *Fast* (default) records the virtual screen through the
  desktop's screen-sharing portal: KDE asks once which screen to share
  (choose **URDP-Tablet**; it remembers the answer), and GStreamer encodes
  each frame on the GPU through VA-API: as H.264 when the GPU and the
  tablet's browser can (WebCodecs, which needs the HTTPS address or a USB
  cable), else as JPEGs, on the CPU if need be. The tablet gets up to 60
  frames a second a few hundredths of a second after a change. The page
  answers every picture, from which URDP learns what the network carries:
  over a slow one the H.264 pictures get smaller, then fewer, but never
  older, and once the screen stands still the picture sharpens again.
  *Compatible* uses krfb's own
  VNC stream, which sends at most 10 frames a second, a tenth of a second
  late. Without GStreamer, or when sharing is refused, the page uses that.
- **Sound.** With **Sound: On the tablet**, URDP adds a "URDP Tablet"
  speaker (a PipeWire/PulseAudio null sink, via `pactl` and `parec`) and
  makes it the default output while sharing runs; the tablet plays what it
  gets (48 kHz stereo, under a tenth of a second behind on a good network). Browsers start
  sound only after a touch. When sharing stops, the previous output is the
  default again. A program can still be sent elsewhere in the desktop's
  sound settings.
- **Microphone.** With **Microphone: The tablet's microphone**, URDP adds a
  "URDP Tablet Microphone" input (a null sink played into with `pacat`, and
  a source remapped from it) and makes it the default input while sharing
  runs, so calls and recordings hear the tablet. The browser asks once for
  the microphone and cleans the sound first: its echo cancelling keeps the
  computer's sound, playing from the tablet, out of it. The tablet records
  only while a program here records from that input (a few seconds longer,
  so a program that reopens it does not toggle it), which spares its
  battery. The previous input comes back when sharing stops.
- **Camera.** With **Camera: The tablet's front/back camera**, the page
  sends what that camera sees as JPEGs (up to 30 a second), and GStreamer
  turns them into a 1280 × 720 camera on this computer, "URDP Tablet
  Camera", while sharing runs (an upright tablet gets black bars at the
  sides). When a `v4l2loopback` device named "URDP Tablet Camera" is loaded and
  writable, URDP uses it (never another program's loopback camera),
  and every program sees the camera. Without one, URDP makes a PipeWire
  camera, which programs that use PipeWire see (OBS, Firefox, KDE's own)
  and others do not. With the `v4l2loopback` camera the tablet's camera runs
  only while a program here has it open; the PipeWire camera cannot tell,
  so the tablet's camera runs while sharing runs. To load the module (as
  root; the second line keeps it after a restart):

  ```bash
  sudo modprobe v4l2loopback exclusive_caps=1 card_label="URDP Tablet Camera"
  echo v4l2loopback | sudo tee /etc/modules-load.d/v4l2loopback.conf
  echo 'options v4l2loopback exclusive_caps=1 card_label="URDP Tablet Camera"' | sudo tee /etc/modprobe.d/v4l2loopback.conf
  ```
- **HTTPS.** Browsers give only HTTPS pages the microphone and camera, so URDP makes
  its own certificate with `openssl` (kept in `~/.config/urdp/tablet-tls/`)
  and serves the page over HTTPS; an old `http://` address is sent on. A
  local address cannot have a certificate a browser trusts, so the first
  time the tablet's browser warns that the connection is not private:
  choose *Advanced* and continue. To be sure the tablet reached this
  computer, tap the warning beside the address there, open the certificate
  and compare its SHA-256 fingerprint (in Chrome the certificate's, not the
  public key's) with the one URDP's window shows while sharing. If the browser lets you open the certificate on the warning page,
  check it before continuing: a page that is not URDP's could read the code
  from the address or from what the browser kept. If the fingerprints differ,
  someone is in between: press **New Code**, close every tab with the address
  in the tablet's browser, then connect over a network you trust or by USB
  cable; whoever was in between may already have seen the screen and typed
  on this computer. Without `openssl` the page stays on plain HTTP and the
  microphone and camera are not offered.
- **Screen stays on.** The page holds a screen wake lock and also plays a
  tiny silent video behind the picture, which keeps Android from dimming the
  tablet where the wake lock is not available. While the page is hidden (the
  tablet's screen off, another app in front) no pictures are sent; the
  newest comes at once when it is back.
- **Access.** Everything but the page files needs the code, which travels in
  the URL fragment (never sent to the server or in a Referer) and is then
  kept in the tablet browser. The code itself never crosses the network: the
  page answers a one-time challenge with a key made from it (PBKDF2), gets a
  ticket valid for a minute, and receives the VNC password sealed with that
  key. An address that gives 5 wrong answers waits a minute; after 200 in all,
  access is blocked until sharing is started again. **New Code** disconnects
  everyone and gives the VNC server a new password.
- **Whoever has the code controls this session.** The keyboard reaches every
  window, terminals included, like a keyboard plugged into the computer. The
  connection is encrypted, so someone who watches the network sees nothing;
  but the browser cannot tell URDP's certificate from another one, so someone
  who can alter the network's traffic could pose as this computer when the
  tablet first connects. Comparing the certificate's fingerprint (see HTTPS)
  shows whether that happened; on plain HTTP nothing shows it, and it can
  happen at any time. Use it on a home or office network you trust, or over a VPN such as
  Tailscale. Other users of this computer can read the VNC password from the
  process list (`krfb-virtualmonitor` takes it only as an argument) and view,
  not control, the screen.
- **Firewall.** If one is active, allow the port from the local network, for
  example `sudo ufw allow from 192.168.1.0/24 to any port 1701 proto tcp`.
- **VPNs.** A VPN that takes over the local network's route (for example
  Tailscale accepting a subnet route of your own LAN) sends the answers to
  the tablet into the tunnel; the window warns when it detects this.

## Codecs — is there H.265?

No. The RDP protocol defines no H.265/HEVC codec; the ceiling is H.264
(AVC444). Full evidence, and where the "but my system uses H.265" impression
comes from: [docs/codecs.md](docs/codecs.md).

At startup the application reads `xfreerdp3 /buildconfig` and shows, on the
Experience tab, which codecs the installed FreeRDP really supports; codecs that
were not compiled in are greyed out. This matters, because FreeRDP's `/gfx`
parser **silently ignores** values it does not recognise — a wrong codec name
does nothing at all, without an error.

## Profiles and files

- Profiles: `~/.config/urdp/profiles.json`
- Passwords: libsecret (KDE Wallet / GNOME Keyring). They are **never** written
  to the configuration file and never passed on the command line — `/from-stdin`
  feeds them through the process' standard input, so they do not show up in
  `ps`. The credential prompt's "Remember me" box can start saving one;
  clearing it deletes the stored password.
- **Save As** writes a real `.rdp` file that `mstsc.exe` can open on Windows,
  and **Open** reads the `.rdp` files mstsc writes.

## When a connection fails

FreeRDP reports a single error for every unreachable host:
`ERRCONNECT_CONNECT_FAILED`. A wrong name, a sleeping machine and a broken VPN
route all produce that same line. The application then probes the host itself
and says which one it is:

- the name does not resolve,
- the address answers but the port is closed (Remote Desktop is off),
- or nothing answers at all (machine asleep, firewall, or the route to that
  address is broken).

The **Test** button on the General tab runs the same probe before you connect.

## Known limits

- **Copying screenshots from Windows.** FreeRDP 3.31 cannot turn a Windows
  `CF_DIB` with `BI_BITFIELDS` compression — the layout Windows uses for
  screenshots — into PNG, so Linux applications (which ask for PNG first) paste
  nothing. The same image does arrive intact as BMP. While a session runs, a
  small helper (`urdp/clipfix.py`) spots a clipboard whose PNG is unreadable but
  whose BMP is fine, converts it with Qt and puts a proper image back. It never
  touches a clipboard whose PNG already works.

- **Copying files from Windows.** FreeRDP 3.32 exposes the copied files under
  `/tmp/com.freerdp.client.cliprdr.<pid>/` but cannot turn Windows' file list
  into `text/uri-list` (its converter is handed the wrong format id), so a file
  manager pastes nothing. `urdp/native/filelist.c`, preloaded into `xfreerdp3`,
  builds that list itself whenever FreeRDP returns none. It is compiled once
  with the system C compiler (`cc`) and cached in `~/.cache/urdp/`; without a
  compiler the session still runs, only without this fix. FreeRDP 3.33 fixed
  the conversion itself, and this part of the library then stays out of the way.

- **Copying large files to Windows.** `xfreerdp3` drops its list of local files
  whenever the X selection is announced again, which a Wayland desktop does when
  the session window loses focus, even though nothing new was copied. Windows
  then fails mid-copy with "unspecified error". The same preloaded library keeps
  the list unless the server itself announces new clipboard content. Copying
  something else on Windows during a transfer still aborts it.

- **Several monitors with fractional scaling.** KDE's XWayland gives X11
  programs every monitor's position and size rounded each on its own. Monitors
  that touch in the display settings can then end up a pixel apart, and FreeRDP
  refuses to connect with all of them ("Monitor configuration has gaps"). The
  same preloaded library (`urdp/native/monitors.c`) moves such edges together,
  by a few pixels at most; without a C compiler there is no library, and
  FreeRDP keeps refusing. Wider gaps and overlaps stay as they are, and the
  application then says what to change.

- The Windows side must be a **Pro / Enterprise / Education** edition. Home has
  no RDP server.
- The certificate question cannot be shown, because the application has no
  terminal; the policy is chosen in advance on the **Advanced** tab. "Warn me"
  stores the certificate on first connect (TOFU) and refuses the connection if
  it later changes.
- Smart sizing works only for a single monitor in windowed mode, and never
  together with dynamic resolution (FreeRDP refuses the pair; dynamic
  resolution wins). With multiple monitors, dynamic resolution tells the
  remote computer when a monitor is added, removed or resized.
- On Wayland, FreeRDP's X11 client is used through XWayland. The native Wayland
  client `wlfreerdp3` is avoided because its multi-monitor support is not
  reliable. XWayland always reports the keyboard layout as US English, so
  with **Keyboard layout: Automatic** URDP asks the desktop (KDE, GNOME or
  systemd-localed) for the layout and passes it on; otherwise Windows would
  switch to English (United States).

## Development

```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v
```

The tests cover the non-GUI core: command generation, `.rdp` conversion,
profile parsing, monitor-list parsing, the reachability probe, translation
integrity, and the tablet screen's sizing, layout, QR codes and web bridge.

| File | Responsibility |
|---|---|
| `profile.py` | Settings model, connection-speed presets |
| `rdpcmd.py` | `Profile` → `xfreerdp3` command line, validation |
| `rdpfile.py` | Read/write `.rdp` |
| `store.py` | `profiles.json` |
| `keyring.py` | `secret-tool` wrapper |
| `monitors.py` | Parses `xfreerdp3 /list:monitor` |
| `capabilities.py` | Codec detection via `xfreerdp3 /buildconfig` |
| `probe.py` | Name resolution + TCP probe for failure diagnosis |
| `session.py` | Process supervision and error diagnosis |
| `i18n.py`, `locale/` | Translation |
| `theme.py`, `widgets.py` | Dark theme and shared pieces |
| `tab_*.py` | The five tabs |
| `mainwindow.py` | Window, profile management, connect flow |
| `tablet.py`, `tabletdialog.py`, `tabletaudio.py`, `tabletvideo.py`, `h264helper.py`, `tabletmic.py`, `tabletcamera.py`, `tabletcable.py`, `tablettls.py`, `web/` | Second screen: virtual screen, web server, sound, fast picture, microphone, camera, USB cable, HTTPS, page |
| `qr.py` | Small QR encoder for the tablet address |

## Licence

MIT. `urdp/web/novnc/` is an unmodified copy of noVNC 1.7.0 (`core/` and
`vendor/pako/`), under the MPL 2.0 and, for pako, MIT; see the licence files
in that folder.
