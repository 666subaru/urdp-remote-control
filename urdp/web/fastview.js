// The fast picture: the computer sends the screen over a WebSocket, as H.264
// where the browser can decode it, else as JPEGs, and each picture is drawn
// as it arrives.  Every one is answered with "a", from which the computer
// learns how much this tablet's line carries.  When JPEGs come faster than
// the tablet decodes them, only the newest waits, so the picture never lags
// behind; H.264 pictures build on each other, so there the answers wait.
// While the page is hidden (the tablet's screen off, another app in front)
// it tells the computer to pause, so no pictures are sent and decoded for
// nobody.  It offers what tablet.js uses of noVNC's RFB (the canvas, connect
// and disconnect events, disconnect()), so the rest of the page works the
// same with either picture.

// Pictures inside the decoder before further answers wait, and how long
// (ms) it may keep that many before it counts as stuck.
const BUSY = 3, STUCK = 2000;
// The close code that says another page took this one's place.
const TAKEN = 4001;
const COLOURS = { primaries: 'bt709', transfer: 'bt709', matrix: 'bt709', fullRange: false };

let h264;

/** Whether this browser decodes the computer's H.264 (WebCodecs needs HTTPS). */
export function decodesH264() {
  h264 = h264 || (async () => {
    if (typeof VideoDecoder === 'undefined') return false;
    try {
      const { supported } = await VideoDecoder.isConfigSupported({
        codec: 'avc1.640033', codedWidth: 1920, codedHeight: 1200, optimizeForLatency: true,
      });
      return !!supported;
    } catch (e) {
      return false;
    }
  })();
  return h264;
}

/** The codec's name for WebCodecs, from the parameter set in a key picture. */
function codecOf(unit) {
  for (let i = 0; i + 6 < unit.length; i++) {
    if (unit[i] === 0 && unit[i + 1] === 0 && unit[i + 2] === 1 && (unit[i + 3] & 31) === 7) {
      return 'avc1.' + [unit[i + 4], unit[i + 5], unit[i + 6]]
        .map((b) => b.toString(16).padStart(2, '0')).join('');
    }
  }
  return '';
}

export default class FastView extends EventTarget {
  constructor(target, url) {
    super();
    this._canvas = document.createElement('canvas');
    this._canvas.className = 'fast';
    this._context = this._canvas.getContext('2d', { alpha: false });
    target.appendChild(this._canvas);
    this.everConnected = false;
    this._pending = null;                  // the JPEG that waits
    this._drawing = false;
    this._decoder = null;                  // of H.264
    this._codec = '';
    this._inside = 0;                      // pictures it holds
    this._owed = 0;                        // answers that wait for it
    this._time = 0;
    this._newest = null;                   // decoded, not drawn yet
    this._faults = 0;
    this._gone = false;
    this._fit = () => this._resize();
    window.addEventListener('resize', this._fit);
    this._sock = new WebSocket(url);
    this._sock.binaryType = 'arraybuffer';
    this._sock.addEventListener('message', (ev) => this._frame(ev.data));
    this._sock.addEventListener('open', () => { if (document.hidden) this._tell('pause'); });
    this._shown = () => {
      // A decoder kept in the background may be taken away by the system.
      if (document.hidden) this._dropDecoder();
      this._tell(document.hidden ? 'pause' : 'resume');
    };
    document.addEventListener('visibilitychange', this._shown);
    this._sock.addEventListener('close', (ev) => this._closed(ev.code === TAKEN));
    this._sock.addEventListener('error', () => this._sock.close());
  }

  _tell(word) {
    if (this._sock.readyState === WebSocket.OPEN) this._sock.send(word);
  }

  _frame(data) {
    const kind = new Uint8Array(data, 0, 1)[0];
    if (kind === 1 || kind === 2) {
      this._owed++;
      this._unit(kind === 2, new Uint8Array(data, 1));
      this._answer();
      return;
    }
    this._tell('a');
    if (this._decoder) this._dropDecoder();
    this._pending = data;
    if (!this._drawing) this._draw();
  }

  // ------------------------------------------------------------- H.264
  _unit(key, unit) {
    if (document.hidden) return;
    try {
      if (key) this._prepare(codecOf(unit));
      if (!this._decoder) return;          // waits for a key picture
      this._decoder.decode(new EncodedVideoChunk({
        type: key ? 'key' : 'delta', timestamp: this._time += 1000, data: unit,
      }));
      if (!this._inside++) this._watch();
    } catch (e) {
      this._broken();
    }
  }

  _prepare(codec) {
    if (this._decoder && codec === this._codec) return;
    if (!this._decoder) {
      const decoder = new VideoDecoder({
        output: (picture) => {
          if (decoder === this._decoder) this._decoded(picture);
          else picture.close();
        },
        error: () => { if (decoder === this._decoder) this._broken(); },
      });
      this._decoder = decoder;
      this._inside = 0;
    }
    this._codec = codec;
    this._decoder.configure({ codec, optimizeForLatency: true, colorSpace: COLOURS });
  }

  _decoded(picture) {
    this._inside--;
    this._watch();
    if (this._newest) this._newest.close();
    else requestAnimationFrame(() => this._paint());
    this._newest = picture;
    this._answer();
  }

  _paint() {
    const picture = this._newest;
    this._newest = null;
    if (!picture) return;
    if (!this._gone) this._show(picture, picture.displayWidth, picture.displayHeight);
    picture.close();
  }

  _answer() {
    while (this._owed && this._inside <= BUSY) {
      this._owed--;
      this._tell('a');
    }
  }

  // A decoder that keeps everything is as bad as one that fails.
  _watch() {
    clearTimeout(this._watching);
    this._watching = setTimeout(() => { if (this._inside > BUSY) this._broken(); }, STUCK);
  }

  _dropDecoder() {
    clearTimeout(this._watching);
    const decoder = this._decoder;
    this._decoder = null;
    this._codec = '';
    this._inside = 0;
    if (decoder && decoder.state !== 'closed') decoder.close();
    if (this._newest) { this._newest.close(); this._newest = null; }
    this._answer();
  }

  // Once can be chance (the system took the decoder away); twice is not.
  _broken() {
    this._dropDecoder();
    this._tell(++this._faults < 2 ? 'key' : 'jpeg');
  }

  // -------------------------------------------------------------- JPEG
  async _draw() {
    this._drawing = true;
    while (this._pending && !this._gone) {
      const data = this._pending;
      this._pending = null;
      let image;
      try {
        image = await createImageBitmap(new Blob([data], { type: 'image/jpeg' }));
      } catch (e) {
        continue;                          // a damaged frame: wait for the next
      }
      this._show(image, image.width, image.height);
      image.close();
    }
    this._drawing = false;
  }

  // -------------------------------------------------------------- both
  _show(image, width, height) {
    if (width !== this._canvas.width || height !== this._canvas.height) {
      this._canvas.width = width;
      this._canvas.height = height;
      this._resize();
    }
    this._context.drawImage(image, 0, 0);
    if (!this.everConnected) {
      this.everConnected = true;
      this.dispatchEvent(new Event('connect'));
    }
  }

  // As large as fits, centred, keeping the screen's shape (like noVNC's
  // scaleViewport).
  _resize() {
    const w = this._canvas.width, h = this._canvas.height;
    if (!w || !h) return;
    const scale = Math.min(window.innerWidth / w, window.innerHeight / h);
    Object.assign(this._canvas.style, {
      width: `${w * scale}px`,
      height: `${h * scale}px`,
      left: `${(window.innerWidth - w * scale) / 2}px`,
      top: `${(window.innerHeight - h * scale) / 2}px`,
    });
  }

  _closed(taken) {
    if (this._gone) return;
    this._gone = true;
    this._dropDecoder();
    window.removeEventListener('resize', this._fit);
    document.removeEventListener('visibilitychange', this._shown);
    this._canvas.remove();
    this.dispatchEvent(Object.assign(new Event('disconnect'), { taken: !!taken }));
  }

  disconnect() {
    this._sock.close();
    this._closed();
  }

  // The VNC fallback input of tablet.js has nowhere to go here.
  _sendMouse() {}
}
