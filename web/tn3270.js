// Terminals for the HMC's integrated consoles.
//   Term3270: a 3278 model 2 (24 x 80) display station: 3270 data stream
//             commands and orders, fields, keyboard and AID keys.
//   TermAscii: a line-mode terminal for 3215/1052 consoles.

// EBCDIC code page 037 to Unicode (generated from Python's cp037 codec).
const E2A = [0,1,2,3,156,9,134,127,151,141,142,11,12,13,14,15,16,17,18,19,157,133,8,135,24,25,146,143,28,29,30,31,128,129,130,131,132,10,23,27,136,137,138,139,140,5,6,7,144,145,22,147,148,149,150,4,152,153,154,155,20,21,158,26,32,160,226,228,224,225,227,229,231,241,162,46,60,40,43,124,38,233,234,235,232,237,238,239,236,223,33,36,42,41,59,172,45,47,194,196,192,193,195,197,199,209,166,44,37,95,62,63,248,201,202,203,200,205,206,207,204,96,58,35,64,39,61,34,216,97,98,99,100,101,102,103,104,105,171,187,240,253,254,177,176,106,107,108,109,110,111,112,113,114,170,186,230,184,198,164,181,126,115,116,117,118,119,120,121,122,161,191,208,221,222,174,94,163,165,183,169,167,182,188,189,190,91,93,175,168,180,215,123,65,66,67,68,69,70,71,72,73,173,244,246,242,243,245,125,74,75,76,77,78,79,80,81,82,185,251,252,249,250,255,92,247,83,84,85,86,87,88,89,90,178,212,214,210,211,213,48,49,50,51,52,53,54,55,56,57,179,219,220,217,218,159];
const A2E = (() => { const m = new Map(); E2A.forEach((u, e) => { if (!m.has(u)) m.set(u, e); }); return m; })();

// 6-bit values used in 12-bit buffer addresses.
const ADDR_CODE = [
  0x40, 0xC1, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0x4A, 0x4B, 0x4C, 0x4D, 0x4E, 0x4F,
  0x50, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0x5A, 0x5B, 0x5C, 0x5D, 0x5E, 0x5F,
  0x60, 0x61, 0xE2, 0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0x6A, 0x6B, 0x6C, 0x6D, 0x6E, 0x6F,
  0xF0, 0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8, 0xF9, 0x7A, 0x7B, 0x7C, 0x7D, 0x7E, 0x7F,
];

const AID = {
  ENTER: 0x7D, CLEAR: 0x6D, PA1: 0x6C, PA2: 0x6E, PA3: 0x6B, NONE: 0x60,
  PF: [0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8, 0xF9, 0x7A, 0x7B, 0x7C,
       0xC1, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0x4A, 0x4B, 0x4C],
};

// Field attribute bits.
const FA_PROTECTED = 0x20, FA_NUMERIC = 0x10, FA_DISPLAY = 0x0C, FA_MDT = 0x01;
// Orders.
const ORD_SF = 0x1D, ORD_SFE = 0x29, ORD_SBA = 0x11, ORD_IC = 0x13, ORD_PT = 0x05,
  ORD_RA = 0x3C, ORD_EUA = 0x12, ORD_GE = 0x08, ORD_SA = 0x28, ORD_MF = 0x2C;

class Term3270 {
  constructor(el, send) {
    this.rows = 24; this.cols = 80; this.size = this.rows * this.cols;
    this.buf = new Uint8Array(this.size);       // EBCDIC characters
    this.fa = new Int16Array(this.size).fill(-1); // field attribute at a position, or -1
    this.cursor = 0;
    this.locked = true;     // until the host restores the keyboard
    this.insert = false;
    this.message = "";      // shown in the operator information area
    this.send = send;       // (Uint8Array) => void
    this.el = el;
    this.screen = h("pre", { class: "t3270-screen", tabindex: "0" });
    this.oia = h("div", { class: "t3270-oia" });
    el.append(this.screen, this.oia);
    this.screen.addEventListener("keydown", (e) => this.key(e));
    this.screen.addEventListener("mousedown", (e) => this.click(e));
    this.render();
  }

  // ------------------------------------------------------------ addresses
  decode(b1, b2) {
    if ((b1 & 0xC0) === 0) return (((b1 & 0x3F) << 8) | b2) % this.size;  // 14-bit
    return (((b1 & 0x3F) << 6) | (b2 & 0x3F)) % this.size;                  // 12-bit
  }
  encode(a) { return [ADDR_CODE[(a >> 6) & 0x3F], ADDR_CODE[a & 0x3F]]; }
  next(a) { return (a + 1) % this.size; }

  formatted() { return this.fa.some((v) => v >= 0); }
  // Position of the attribute of the field that holds `pos`, or -1 (unformatted).
  fieldOf(pos) {
    for (let i = 0, p = pos; i < this.size; i++, p = (p - 1 + this.size) % this.size)
      if (this.fa[p] >= 0) return p;
    return -1;
  }
  isProtected(pos) {
    if (this.fa[pos] >= 0) return true;
    const f = this.fieldOf(pos);
    return f >= 0 && (this.fa[f] & FA_PROTECTED) !== 0;
  }
  // First data position of the next unprotected field after `pos`.
  nextUnprotected(pos) {
    for (let i = 0, p = this.next(pos); i < this.size; i++, p = this.next(p))
      if (this.fa[p] >= 0 && !(this.fa[p] & FA_PROTECTED) && this.fa[this.next(p)] < 0) return this.next(p);
    return this.formatted() ? pos : pos;
  }
  fieldEnd(start) {  // position after the last data position of a field
    let p = start;
    for (let i = 0; i < this.size && this.fa[p] < 0; i++) p = this.next(p);
    return p;
  }

  // ------------------------------------------------------------ host data
  process(rec) {
    if (!rec.length) return;
    const cmd = rec[0];
    switch (cmd) {
      case 0xF5: case 0x05: case 0x7E: case 0x0D:   // Erase/Write, Erase/Write Alternate
        this.buf.fill(0); this.fa.fill(-1); this.cursor = 0;
        this.write(rec, 0);
        break;
      case 0xF1: case 0x01:                          // Write
        this.write(rec, this.cursor);
        break;
      case 0xF2: case 0x02:                          // Read Buffer
        this.send(this.readBuffer(AID.NONE));
        break;
      case 0xF6: case 0x06: case 0x6E: case 0x0E:    // Read Modified (All)
        this.send(this.readModified(AID.NONE, cmd === 0x6E || cmd === 0x0E));
        break;
      case 0x6F: case 0x0F:                          // Erase All Unprotected
        for (let p = 0; p < this.size; p++) {
          if (this.fa[p] >= 0) this.fa[p] &= ~FA_MDT;
          else if (!this.isProtected(p)) this.buf[p] = 0;
        }
        this.cursor = this.formatted() ? this.nextUnprotected(this.size - 1) : 0;
        this.locked = false;
        break;
      case 0xF3: case 0x11:                          // Write Structured Field
        this.structuredFields(rec);
        break;
      default:
        this.message = `Command ${cmd.toString(16)} not supported`;
    }
    this.render();
  }

  write(rec, addr) {
    if (rec.length < 2) return;
    const wcc = rec[1];
    if (wcc & 0x01) for (let p = 0; p < this.size; p++) if (this.fa[p] >= 0) this.fa[p] &= ~FA_MDT;
    let i = 2;
    const put = (ch) => { this.fa[addr] = -1; this.buf[addr] = ch; addr = this.next(addr); };
    while (i < rec.length) {
      const b = rec[i];
      if (b === ORD_SF) {
        this.fa[addr] = rec[i + 1] ?? 0; this.buf[addr] = 0; addr = this.next(addr); i += 2;
      } else if (b === ORD_SFE || b === ORD_MF) {
        const n = rec[i + 1] ?? 0;
        let attr = b === ORD_MF && this.fa[addr] >= 0 ? this.fa[addr] : 0;
        for (let k = 0; k < n; k++) if (rec[i + 2 + 2 * k] === 0xC0) attr = rec[i + 3 + 2 * k];
        if (b === ORD_SFE || this.fa[addr] >= 0) { this.fa[addr] = attr; this.buf[addr] = 0; }
        if (b === ORD_SFE) addr = this.next(addr);
        i += 2 + 2 * n;
      } else if (b === ORD_SBA) {
        addr = this.decode(rec[i + 1], rec[i + 2]); i += 3;
      } else if (b === ORD_IC) {
        this.cursor = addr; i += 1;
      } else if (b === ORD_PT) {
        // to the next unprotected field (or the start of the buffer)
        let p = addr, found = false;
        for (let k = 0; k < this.size; k++) {
          if (this.fa[p] >= 0 && !(this.fa[p] & FA_PROTECTED)) { addr = this.next(p); found = true; break; }
          p = this.next(p);
          if (p === 0) break;
        }
        if (!found) addr = 0;
        i += 1;
      } else if (b === ORD_RA) {
        const stop = this.decode(rec[i + 1], rec[i + 2]);
        let ch = rec[i + 3], len = 4;
        if (ch === ORD_GE) { ch = rec[i + 4]; len = 5; }
        do { put(ch); } while (addr !== stop);
        i += len;
      } else if (b === ORD_EUA) {
        const stop = this.decode(rec[i + 1], rec[i + 2]);
        do {
          if (this.fa[addr] < 0 && !this.isProtected(addr)) this.buf[addr] = 0;
          addr = this.next(addr);
        } while (addr !== stop);
        i += 3;
      } else if (b === ORD_GE) {
        put(rec[i + 1]); i += 2;
      } else if (b === ORD_SA) {
        i += 3;  // character attributes (colour, highlighting): not shown
      } else {
        put(b); i += 1;
      }
    }
    if (wcc & 0x02) { this.locked = false; this.message = ""; }
    if (wcc & 0x04) this.alarm();
  }

  structuredFields(rec) {
    // Structured fields (WSF) are not supported: this terminal identifies
    // itself as a plain 3278-2, which hosts do not query.
    this.message = "WSF ignored";
  }

  // ------------------------------------------------------------ inbound
  readModified(aid, all = false) {
    const out = [aid];
    if ([AID.CLEAR, AID.PA1, AID.PA2, AID.PA3].includes(aid) && !all) return new Uint8Array(out);
    out.push(...this.encode(this.cursor));
    if (!this.formatted()) {
      for (let p = 0; p < this.size; p++) if (this.buf[p]) out.push(this.buf[p]);
      return new Uint8Array(out);
    }
    for (let p = 0; p < this.size; p++) {
      if (this.fa[p] >= 0 && (this.fa[p] & FA_MDT)) {
        const start = this.next(p);
        out.push(ORD_SBA, ...this.encode(start));
        for (let q = start; this.fa[q] < 0; q = this.next(q)) {
          if (this.buf[q]) out.push(this.buf[q]);
          if (this.next(q) === p) break;
        }
      }
    }
    return new Uint8Array(out);
  }

  readBuffer(aid) {
    const out = [aid, ...this.encode(this.cursor)];
    for (let p = 0; p < this.size; p++) {
      if (this.fa[p] >= 0) out.push(ORD_SF, this.fa[p]);
      else out.push(this.buf[p]);
    }
    return new Uint8Array(out);
  }

  aid(code) {
    if (this.locked && code !== AID.CLEAR) { this.alarm(); return; }
    if (code === AID.CLEAR) { this.buf.fill(0); this.fa.fill(-1); this.cursor = 0; }
    this.send(this.readModified(code));
    this.locked = true;
    this.insert = false;
    this.message = "";
    this.render();
  }

  // ------------------------------------------------------------ keyboard
  alarm() { this.screen.classList.add("alarm"); setTimeout(() => this.screen.classList.remove("alarm"), 150); }
  inhibit(text) { this.message = text; this.alarm(); this.render(); }

  type(ch) {
    if (this.locked) return this.inhibit("X SYSTEM");
    const pos = this.cursor;
    if (this.isProtected(pos)) return this.inhibit("X PROT");
    const f = this.fieldOf(pos);
    if (f >= 0 && (this.fa[f] & FA_NUMERIC) && !/[0-9.\-]/.test(ch)) return this.inhibit("X NUM");
    const e = A2E.get(ch.charCodeAt(0));
    if (e === undefined) return this.inhibit("X WHAT");
    if (this.insert) {
      const end = f >= 0 ? this.fieldEnd(pos) : this.size;
      const last = (end - 1 + this.size) % this.size;
      if (this.buf[last]) return this.inhibit("X OVERFLOW");
      for (let p = last; p !== pos; p = (p - 1 + this.size) % this.size) this.buf[p] = this.buf[(p - 1 + this.size) % this.size];
    }
    this.buf[pos] = e;
    if (f >= 0) this.fa[f] |= FA_MDT;
    this.cursor = this.next(pos);
    if (this.fa[this.cursor] >= 0) this.cursor = this.nextUnprotected(this.cursor);
    this.message = "";
    this.render();
  }

  deleteChar() {
    if (this.locked) return this.inhibit("X SYSTEM");
    if (this.isProtected(this.cursor)) return this.inhibit("X PROT");
    const f = this.fieldOf(this.cursor);
    const end = f >= 0 ? this.fieldEnd(this.cursor) : this.size;
    let p = this.cursor;
    while (this.next(p) !== end && this.fa[this.next(p)] < 0 && this.next(p) !== 0) { this.buf[p] = this.buf[this.next(p)]; p = this.next(p); }
    this.buf[p] = 0;
    if (f >= 0) this.fa[f] |= FA_MDT;
    this.render();
  }

  eraseEOF() {
    if (this.locked) return this.inhibit("X SYSTEM");
    if (this.isProtected(this.cursor)) return this.inhibit("X PROT");
    const f = this.fieldOf(this.cursor);
    for (let p = this.cursor; this.fa[p] < 0; p = this.next(p)) { this.buf[p] = 0; if (this.next(p) === this.cursor || (f < 0 && this.next(p) === 0)) break; }
    if (f >= 0) this.fa[f] |= FA_MDT;
    this.render();
  }

  moveTo(p) { this.cursor = (p + this.size) % this.size; this.render(); }

  tab(back = false) {
    if (!this.formatted()) { this.moveTo(0); return; }
    if (!back) { this.moveTo(this.nextUnprotected(this.cursor)); return; }
    // back to the start of this field, or of the previous unprotected field
    let p = (this.cursor - 1 + this.size) % this.size;
    for (let k = 0; k < this.size; k++, p = (p - 1 + this.size) % this.size) {
      if (this.fa[p] >= 0 && !(this.fa[p] & FA_PROTECTED) && this.fa[this.next(p)] < 0 && this.next(p) !== this.cursor) { this.moveTo(this.next(p)); return; }
    }
  }

  key(e) {
    const pf = /^F(\d{1,2})$/.exec(e.key);
    let handled = true;
    if (pf && +pf[1] <= 12) this.aid(AID.PF[+pf[1] - 1 + (e.shiftKey ? 12 : 0)]);
    else if (e.key === "Enter" && !e.shiftKey) this.aid(AID.ENTER);
    else if (e.key === "Enter" && e.shiftKey) this.moveTo(this.nextUnprotected((Math.floor(this.cursor / this.cols) + 1) * this.cols - 1));
    else if (e.key === "Pause" || (e.key === "Escape" && e.shiftKey)) this.aid(AID.CLEAR);
    else if (e.key === "Escape") { this.locked = false; this.insert = false; this.message = ""; this.render(); }  // Reset
    else if (e.key === "PageUp") this.aid(AID.PA1);
    else if (e.key === "PageDown") this.aid(AID.PA2);
    else if (e.key === "Tab") this.tab(e.shiftKey);
    else if (e.key === "Home") this.moveTo(this.formatted() ? this.nextUnprotected(this.size - 1) : 0);
    else if (e.key === "End") this.eraseEOF();
    else if (e.key === "Insert") { this.insert = !this.insert; this.render(); }
    else if (e.key === "Delete") this.deleteChar();
    else if (e.key === "Backspace") { if (!this.isProtected((this.cursor - 1 + this.size) % this.size)) { this.cursor = (this.cursor - 1 + this.size) % this.size; this.deleteChar(); } else this.inhibit("X PROT"); }
    else if (e.key === "ArrowLeft") this.moveTo(this.cursor - 1);
    else if (e.key === "ArrowRight") this.moveTo(this.cursor + 1);
    else if (e.key === "ArrowUp") this.moveTo(this.cursor - this.cols);
    else if (e.key === "ArrowDown") this.moveTo(this.cursor + this.cols);
    else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) this.type(e.key);
    else handled = false;
    if (handled) e.preventDefault();
  }

  click(e) {
    const r = this.screen.getBoundingClientRect();
    const cw = r.width / this.cols, ch = r.height / this.rows;
    const col = Math.min(this.cols - 1, Math.floor((e.clientX - r.left) / cw));
    const row = Math.min(this.rows - 1, Math.floor((e.clientY - r.top) / ch));
    this.moveTo(row * this.cols + col);
    setTimeout(() => this.screen.focus(), 0);
  }

  // ------------------------------------------------------------ display
  render() {
    const esc = (c) => (c === "<" ? "&lt;" : c === ">" ? "&gt;" : c === "&" ? "&amp;" : c);
    let html = "", cls = "", run = "";
    const flush = () => { if (run) html += `<span class="${cls}">${run}</span>`; run = ""; };
    let attr = this.formatted() ? this.fa[this.fieldOf(0)] : -1;
    for (let p = 0; p < this.size; p++) {
      if (this.fa[p] >= 0) attr = this.fa[p];
      let c = " ";
      let k;
      if (attr < 0) k = "u";
      else {
        const prot = attr & FA_PROTECTED, disp = attr & FA_DISPLAY;
        k = (prot ? "p" : "u") + (disp === 0x08 ? "i" : "");
        if (disp === 0x0C) k = "n";
      }
      if (this.fa[p] < 0 && k !== "n") {
        const u = E2A[this.buf[p]];
        c = u >= 0x20 && u !== 0x7F && !(u >= 0x80 && u < 0xA0) ? esc(String.fromCharCode(u)) : " ";
      }
      if (p === this.cursor) { flush(); html += `<span class="${k} cur">${c}</span>`; }
      else { if (k !== cls) { flush(); cls = k; } run += c; }
      if ((p + 1) % this.cols === 0) { flush(); html += "\n"; }
    }
    flush();
    this.screen.innerHTML = html;
    this.oia.style.width = this.screen.offsetWidth + "px";
    const row = Math.floor(this.cursor / this.cols) + 1, col = (this.cursor % this.cols) + 1;
    this.oia.textContent = `4A  ${this.locked ? "X SYSTEM" : "        "}  ${this.message.padEnd(12)}  ${this.insert ? "INSERT" : "      "}` +
      `${" ".repeat(20)}${String(row).padStart(3, "0")}/${String(col).padStart(3, "0")}`;
  }
}

// Line-mode console (3215/1052): text out, lines in.
class TermAscii {
  constructor(el, send) {
    this.send = send;
    this.out = h("pre", { class: "tascii-screen" });
    this.line = "";
    el.append(this.out);
  }
  write(bytes) {
    const atBottom = this.out.scrollTop + this.out.clientHeight >= this.out.scrollHeight - 20;
    let text = "";
    for (const b of bytes) {
      if (b === 0x0D) continue;
      if (b === 0x07) { this.out.classList.add("alarm"); setTimeout(() => this.out.classList.remove("alarm"), 150); continue; }
      if (b === 0x08) { text = text.slice(0, -1); continue; }
      if (b === 0x0A || b === 0x09 || (b >= 0x20 && b < 0x7F) || b >= 0xA0) text += String.fromCharCode(b);
    }
    this.out.append(text);
    if (this.out.textContent.length > 200000) this.out.textContent = this.out.textContent.slice(-150000);
    if (atBottom) this.out.scrollTop = this.out.scrollHeight;
  }
  input(text) { this.send(new TextEncoder().encode(text + "\r\n")); }
}
