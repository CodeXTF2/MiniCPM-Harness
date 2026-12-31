// Injected into every page. Describes what is visible as text with numbered controls, in reading order.
(() => {
  if (window.__agent) return;
  // Popup windows would jump in front of the user's work; they become tabs.
  let quiet = 0; const wanted = [];
  addEventListener('click', e => {
    const a = performance.now() < quiet && !e.defaultPrevented && e.composedPath().find(n => n.tagName === 'A' || n.tagName === 'AREA');
    if (a && /^https?:/.test(a.href) && (a.target || document.querySelector('base[target]')?.target || '').toLowerCase() === '_blank' && !a.hasAttribute('download') && !/(^|\s)opener/.test(a.rel)) { e.preventDefault(); wanted.push(a.href); }
  });
  const open = window.open; window.open = function (url, name, features) { return open.call(window, url, name, /noopener|noreferrer/.test(features) ? 'noopener' : undefined); };
  const write = Document.prototype.open; Document.prototype.open = function (...a) { return a.length > 2 ? window.open(...a) : write.apply(this, a); };   // onclick="open(...)" ends up here
  const ids = new WeakMap(), byId = new Map(), watched = new WeakSet(), noisy = new Map(), invalid = [];
  let next = 1, mutations = 0, lastInput = 0, idle = false, snapshot = null, effects = 0, before = 0, seen = 0, waiting = null, looked = false;
  const own = new WeakMap(), shown = new Map();
  const CONTROL = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[contenteditable]:not([contenteditable=false]),[role=button],[role=link],[role=tab],[role=menuitem],[role=menuitemradio],[role=menuitemcheckbox],[role=checkbox],[role=radio],[role=switch],[role=option],[role=combobox],[role=textbox],[role=searchbox],[role=slider],[role=gridcell][tabindex],[role=treeitem],[onclick]';
  const NATIVE = 'a[href],button,input,select,textarea,summary,[contenteditable]:not([contenteditable=false])';
  const EDITABLE = 'textarea,input:not([type=button]):not([type=submit]):not([type=reset]):not([type=image]):not([type=checkbox]):not([type=radio]):not([type=file])';
  const MODAL = 'dialog[open],[aria-modal=true],[role=dialog],[role=alertdialog]';
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'HEAD', 'META', 'LINK', 'TITLE', 'DESC', 'DEFS', 'METADATA', 'AGENT-CURSOR']);
  const clean = (s, n) => { s = (s || '').replace(/\s+/g, ' ').trim(); return s.length > n ? s.slice(0, n - 1) + '…' : s; };
  const idOf = e => { let i = ids.get(e); if (!i) { i = next++; ids.set(e, i); byId.set(i, new WeakRef(e)); } return i; };
  const get = i => { const e = byId.get(i)?.deref(); return e && e.isConnected ? e : null; };
  const css = e => e.ownerDocument.defaultView.getComputedStyle(e);
  const up = e => e.assignedSlot || e.parentElement || e.getRootNode().host || null;       // also out of shadow roots
  const within = (e, a) => { for (; e; e = up(e)) if (e === a) return true; return false; };
  const share = r => Math.max(0, Math.min(r.x + r.w, innerWidth) - Math.max(r.x, 0)) * Math.max(0, Math.min(r.y + r.h, innerHeight) - Math.max(r.y, 0)) / (innerWidth * innerHeight);

  // For reacted(): a part that keeps changing long after the last input moves on its own, and is no effect of anything.
  const moves = e => { for (; e; e = up(e)) if (own.get(e)?.n > 2) return true; return false; };
  const effect = (m, e, now) => {
    if (m.type === 'attributes' && !/^(hidden|open|src|aria-)/.test(m.attributeName)) return false;       // a button that lights up is not the answer yet
    if (now - lastInput > 600 && document.readyState === 'complete') { const o = own.get(e) || { n: 0, at: 0 }; if (now - o.at > 100) { o.n++; o.at = now; own.set(e, o); } }
    return !moves(e);
  };
  // Counts changes, and remembers the parts of the page that change without any input (ads, clocks).
  const watch = root => { if (watched.has(root)) return; watched.add(root); new MutationObserver(list => {
    const c = window.__agentCursor, now = performance.now(); let any = false, real = false;
    for (const m of list) {
      if (m.target === c || [...m.addedNodes, ...m.removedNodes].includes(c)) continue;
      any = true;
      const e = m.target.nodeType === 1 ? m.target : m.target.parentElement || m.target.host;
      if (e && effect(m, e, now)) real = true;
      if (e && (idle || (now - lastInput > 1500 && document.readyState === 'complete'))) noisy.set(e, (noisy.get(e) || 0) + (idle ? 2 : 1));
    }
    if (noisy.size > 300) for (const e of noisy.keys()) if (!e.isConnected || noisy.size > 600) noisy.delete(e);
    if (any) mutations++; if (real) { effects++; waiting?.(); }
  }).observe(root, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['class', 'style', 'value', 'hidden', 'open', 'src', 'aria-expanded', 'aria-checked', 'aria-selected'] }); };
  document.documentElement ? watch(document.documentElement) : addEventListener('DOMContentLoaded', () => watch(document.documentElement));
  for (const t of ['keydown', 'mousedown', 'input']) addEventListener(t, () => { lastInput = performance.now(); if (t !== 'input') before = effects; else { effects++; waiting?.(); } }, true);
  addEventListener('invalid', e => invalid.push(`${name(e.target) || kind(e.target)}: ${e.target.validationMessage}`), true);
  const noise = () => [...noisy].filter(([e, n]) => n > 1 && e.isConnected && share(rect(e)) < .33).map(([e]) => e);

  // The box of an element, or of its content when it has none itself (floated or display:contents children).
  function box(e, depth = 0) {
    const r = e.getBoundingClientRect(); if (r.width > 1 && r.height > 1 || depth > 3) return r;
    for (const c of e.children) { const q = box(c, depth + 1); if (q.width > 1 && q.height > 1) return q; }
    return r;
  }
  // Position in the top window, also for elements inside same-origin frames.
  function offset(doc) {
    let x = 0, y = 0, w = doc.defaultView;
    while (w && w !== window && w.frameElement) { const f = w.frameElement, r = f.getBoundingClientRect(), s = css(f); x += r.left + f.clientLeft + parseFloat(s.paddingLeft); y += r.top + f.clientTop + parseFloat(s.paddingTop); w = w.parent; }
    return { x, y };
  }
  function rect(e) { const r = box(e), o = offset(e.ownerDocument); return { x: r.left + o.x, y: r.top + o.y, w: r.width, h: r.height }; }
  const cross = (a, b) => { const x = Math.max(a.x, b.x), y = Math.max(a.y, b.y); return { x, y, w: Math.min(a.x + a.w, b.x + b.w) - x, h: Math.min(a.y + a.h, b.y + b.h) - y }; };
  const inView = (r, clip = { x: 0, y: 0, w: innerWidth, h: innerHeight }) => { const c = cross(r, clip); return c.w > 1 && c.h > 1; };
  const visible = e => { const r = box(e); return r.width > 1 && r.height > 1 && e.checkVisibility({ opacityProperty: true, visibilityProperty: true }); };

  // ── naming ──
  const field = e => e.tagName === 'LABEL' && e.control || e;                             // a label stands for its hidden checkbox
  const editable = e => e.isContentEditable || e.matches(EDITABLE);
  function labelText(l, e) { if (!l.contains(e) || l === e) return l.innerText; let s = ''; const w = document.createTreeWalker(l, 4); while (w.nextNode()) if (!e.contains(w.currentNode) && css(w.currentNode.parentElement).display !== 'none') s += w.currentNode.data + ' '; return s; }
  function name(e) {
    const f = field(e), labelled = (f.getAttribute('aria-labelledby') || '').split(/\s+/).map(i => i && f.getRootNode().getElementById?.(i)?.innerText).filter(Boolean).join(' ');
    const s = labelled || f.getAttribute('aria-label') || [...(f.labels || [])].map(l => labelText(l, f)).join(' ').trim() || (f.matches('select') || editable(f) ? '' : e.innerText?.trim()) ||
      f.placeholder || f.getAttribute('aria-placeholder') || f.dataset?.placeholder || f.title || f.alt || e.querySelector?.('img[alt]:not([alt=""])')?.alt || e.querySelector?.('[aria-label]')?.getAttribute('aria-label') || e.querySelector?.('svg title')?.textContent ||
      (f.tagName === 'INPUT' && /^(submit|button|reset)$/.test(f.type) ? f.value || { submit: 'Submit', reset: 'Reset' }[f.type] : '') || (f.matches('input,select,textarea') ? f.name : '') || '';
    return clean(s, 90);
  }
  // For controls without any label: something from the code that may tell what it is.
  function hint(e) {
    const h = e.getAttribute('href'); if (h && !/^(#|javascript:)/.test(h)) return clean(h.replace(/^https?:\/\/(www\.)?|[?#].*$/g, ''), 40);
    return clean(e.dataset?.testid || e.id || (typeof e.className === 'string' && e.className.split(/\s+/).find(c => /[a-z]{4}/i.test(c) && !/\d{2}/.test(c))) || '', 30);
  }
  function kind(e) {
    e = field(e); const role = e.getAttribute('role'); if (role && e.matches(CONTROL) && !/^(none|presentation|generic|img|group|region|listitem|article)$/.test(role)) return role;
    const t = e.tagName; if (t === 'A') return 'link'; if (t === 'INPUT') return { submit: 'button', reset: 'button', image: 'button' }[e.type] || (/^(text|email|tel|url|search)$/.test(e.type) ? 'input' : e.type);
    return { BUTTON: 'button', SELECT: 'select', TEXTAREA: 'textarea', SUMMARY: 'button' }[t] || (e.isContentEditable ? 'textarea' : 'clickable');
  }
  function state(e) {
    const f = field(e), ticks = f.type === 'checkbox' || f.type === 'radio'; let s = '';
    if (f.type === 'password') s += f.value ? ' (filled)' : '';
    else if (f.tagName === 'SELECT') s += ` = "${clean([...f.selectedOptions].map(o => o.text).join(', '), 40)}" options: ${[...f.options].slice(0, 15).map(o => clean(o.text, 30)).join(' | ')}${f.options.length > 15 ? ' | …' : ''}`;
    else if (ticks) s += f.checked ? ' (checked)' : ' (not checked)';
    else if (f.type === 'file') s += f.files.length ? ` = "${clean(f.files[0].name, 60)}"` : '';
    else if (f.value && f.matches(EDITABLE)) s += ` = "${clean(f.value, 80)}"`;
    else if (f.isContentEditable && f.innerText.trim()) s += ` = "${clean(f.innerText, 80)}"`;
    for (const [a, l] of [['aria-expanded', 'open'], ['aria-selected', 'selected'], ['aria-checked', 'checked'], ['aria-pressed', 'pressed']]) if (f.getAttribute(a) === 'true' && !(ticks && l === 'checked')) s += ` (${l})`;
    if (/checkbox|switch|radio/.test(f.getAttribute('role')) && f.getAttribute('aria-checked') === 'false') s += ' (not checked)';
    if (f.tagName === 'SUMMARY' && f.parentElement?.open) s += ' (open)';
    if (f.matches(':disabled') || f.getAttribute('aria-disabled') === 'true') s += ' (disabled)'; else if (f.readOnly && f.matches(EDITABLE)) s += ' (read-only)';
    if (f.getRootNode().activeElement === f) s += ' (focused)';
    return s;
  }
  function describe(e, long) { const n = long ? '' : name(e), h = n ? '' : hint(field(e)); return `[${idOf(e)}] ${kind(e)}${long ? ' area' : ` "${n}"`}${h && !long ? ` (no label: ${h})` : ''}${state(e)}`; }

  // ── CAPTCHA ──
  const CAPTCHA = /recaptcha|hcaptcha|challenges\.cloudflare|captcha|arkoselabs|geetest/i;
  const HUMAN = /(confirm|verify|prove|make sure|check(ing)?)\b.{0,40}\b(human|not a (ro)?bot)|select all (the )?(squares|images|pictures)|complete the (following|security) (challenge|check)/i;
  const asksHuman = e => e.innerText?.length < 800 && HUMAN.test(e.innerText) && share(rect(e)) > .02 && e.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  const isCaptcha = e => { const r = rect(e); return r.w > 100 && r.h > 35 && !e.closest('.grecaptcha-badge') && !e.matches('button,input,form,body') && (e.matches('.cf-turnstile,.g-recaptcha,.h-captcha') || CAPTCHA.test(e.src || '')) && e.checkVisibility({ opacityProperty: true, visibilityProperty: true }); };
  function captchas(doc = document, out = []) { // also inside same-origin frames and open shadow roots
    for (const e of doc.querySelectorAll('iframe,.cf-turnstile,.g-recaptcha,.h-captcha,img[src*=captcha i]')) if (isCaptcha(e)) out.push(e); else if (e.tagName === 'IFRAME') try { if (e.contentDocument) captchas(e.contentDocument, out); } catch {}
    for (const e of doc.querySelectorAll('form,' + MODAL)) if (asksHuman(e)) out.push(e);
    for (const e of doc.querySelectorAll('*')) if (e.shadowRoot) captchas(e.shadowRoot, out);
    return out;
  }

  // ── what a click would hit ──
  const deepHit = (doc, x, y) => { let h = doc.elementFromPoint(x, y); while (h?.shadowRoot) { const d = h.shadowRoot.elementFromPoint(x, y); if (!d || d === h) break; h = d; } return h; };
  // The element in the way of a click on e at x,y (in the window of e); null when the click reaches e.
  function blocker(e, x, y) {
    const hit = deepHit(e.ownerDocument, x, y), label = hit?.closest?.('label'); if (!hit) return undefined;
    if (!within(hit, e) && !(label && (label.control === field(e) || label.contains(e)))) return hit;
    for (let w = e.ownerDocument.defaultView; w !== window && w.frameElement; w = w.parent) {
      const f = w.frameElement, r = f.getBoundingClientRect(); x += r.left + f.clientLeft; y += r.top + f.clientTop;
      const h = deepHit(f.ownerDocument, x, y); if (h && h !== f) return h;
    }
    return null;
  }
  const coverOf = (hit, e) => { const inside = a => { for (let t = e; t; t = up(t) || t.ownerDocument.defaultView.frameElement) if (t === a) return true; return false; }; if (inside(hit)) return null; for (let p; (p = up(hit)) && !inside(p);) hit = p; return hit; };
  function coverName(c) {
    const modal = [...document.querySelectorAll(MODAL)].find(visible), mid = coverOf(deepHit(document, innerWidth / 2, innerHeight / 2) || c, document.body.firstElementChild || document.body);
    return clean(c.innerText, 80) || clean(modal?.innerText, 80) || (within(mid, c) ? '' : clean(mid?.innerText, 80)) || c.getAttribute('aria-label') || c.id || c.className?.toString?.() || c.tagName.toLowerCase();
  }

  // ── the outline ──
  function outline(all, limit) {
    const page = { lines: [], size: 0, limit }, top = { lines: [], size: 0, limit: limit / 2 }, links = new Map();
    let out = page, buf = '', owner = null, controls = 0, foreign = 0, pictures = 0, behind = 0, wall = null;
    const view = { x: 0, y: 0, w: innerWidth, h: innerHeight }, main = all ? null : big();
    const push = (s, e) => { if (out.size > out.limit) { out.cut = true; return; } const path = []; if (!all) for (let a = e; a; a = up(a)) path.push(a); out.lines.push({ s, path }); out.size += s.length + 1; };
    const flush = () => { const t = buf.replace(/[^\S\x01]+/g, ' ').replace(/ ?\x01[\x01 ]*/g, '\n').trim(); buf = ''; if (t && /[^|\s]/.test(t)) push(t, owner); };
    function text(n, c) {
      if (!c.shown || c.mute) return;
      let s = n.data;
      if (!all) {
        const g = n.ownerDocument.createRange(), seen = (a, b) => { g.setStart(n, a); g.setEnd(n, b); const r = g.getBoundingClientRect(); return inView({ x: r.left + c.ox, y: r.top + c.oy, w: r.width, h: r.height }, c.clip); };
        if (!seen(0, s.length)) return;
        if (s.length > 400) { let part = ''; for (let i = 0; i < s.length && part.length < 1200; i += 150) if (seen(i, Math.min(i + 150, s.length))) part += s.slice(i, i + 150); else if (part) break; s = part.length >= 1200 ? part + '…' : part; }
      }
      owner = n.parentElement; buf += c.pre ? s.replace(/\n/g, '\x01') : s;
    }
    function visit(n, c) {
      if (page.cut && (all || top.cut)) return;
      if (n.nodeType === 3) { if (n.data.trim()) text(n, c); else buf += ' '; return; }
      const tag = n.nodeType === 1 && n.tagName.toUpperCase(); if (!tag || SKIP.has(tag)) return;
      const st = css(n); if (st.display === 'none' || +st.opacity <= .02 && !all) return;
      const shown = st.visibility === 'visible', fixed = st.position === 'fixed', clip = fixed ? c.view : st.position === 'absolute' ? c.pos : c.clip;
      let r = null; const at = () => r ||= (b => ({ x: b.left + c.ox, y: b.top + c.oy, w: b.width, h: b.height }))(n.getBoundingClientRect());
      if (tag === 'IFRAME') {
        if (!shown || !inView(at(), clip)) return; flush();
        if (isCaptcha(n)) return push('(a CAPTCHA)', n);
        let d = null; try { d = n.contentDocument; } catch {}
        if (d?.body) { const o = offset(d), v = cross(at(), clip); visit(d.body, { ...c, clip: v, pos: v, view: v, ox: o.x, oy: o.y, pre: false }); flush(); }
        else if (r.w > 60 && r.h > 40) { foreign++; push(`(embedded frame${n.title ? ` "${clean(n.title, 50)}"` : ''}: contents only visible in the picture, use click_at)`, n); }
        return;
      }
      const inline = /^inline|^contents|^ruby/.test(st.display);
      if (!all && out === page && shown && (n.matches(MODAL) || fixed && at().w > 1 && !(r.y <= 5 && r.h < innerHeight * .25)) && inView(at(), clip)) { flush(); out = top; body(); flush(); out = page; return; }
      body();
      function body() {
        if (!all && shown && (tag === 'CANVAS' || tag === 'EMBED' || tag === 'OBJECT') && at().w > 100 && inView(r, clip)) { pictures += 2; flush(); push(tag === 'CANVAS' ? '(drawing area: see the picture)' : '(embedded document: see the picture)', n); }
        if (tag === 'IMG' && shown && !c.control && at().w > 150 && r.h > 100 && (all || inView(r, clip))) { pictures++; if (n.alt) { owner = n; buf += ` (image: ${clean(n.alt, 80)}) `; } }
        let mute = c.mute, stand = false;
        if (tag === 'LABEL' && n.control) { if (visible(n.control)) mute = mute || inView(rect(n.control)); else stand = /checkbox|radio|file/.test(n.control.type); }
        const real = stand || n.matches(CONTROL) && (tag !== 'BODY' || n.isContentEditable), pointer = !real && st.cursor === 'pointer' && !c.pointer && tag !== 'BODY' && !(tag === 'LABEL' && n.control);
        if (shown && !c.control && (real || pointer) && !(tag === 'INPUT' && n.labels?.length && !visible(n))) {
          const native = stand || n.matches(NATIVE), b = rect(n), here = b.w > 1 && b.h > 1 && inView(b, clip);
          if (native || !n.querySelector(CONTROL)) {
            if (all && native && !n.isContentEditable) { buf += ' ' + (n.matches('input,textarea,select') ? '' : n.innerText || '') + ' '; return; }
            if (!all && here && !(tag === 'IFRAME')) {
              const long = !native && (n.innerText || '').length > 120;
              if (!(long && share(b) > .7)) {
                const line = b.w && describe(n, long), x = Math.min(Math.max(b.x + b.w / 2, 0), innerWidth - 1), y = Math.min(Math.max(b.y + b.h / 2, 0), innerHeight - 1);
                const hit = blocker(n, x - c.ox, y - c.oy), cover = hit && coverOf(hit, n);
                const key = tag === 'A' && n.href, known = key && links.get(key), nm = key && name(n);
                controls++;
                if (cover && share(rect(cover)) > .4) { behind++; wall = cover; }
                else if (known && (!nm || known.nm === nm)) controls--;                       // the picture and the title of a card are often two links to the same place
                else if (tag === 'A' && inline) { owner = n; buf += ` ${line} `; }
                else { flush(); push(line, n); }
                if (key && !known && !cover) links.set(key, { nm });
                if (!long) return;
              }
            }
          }
        }
        if (!all && n !== main && shown && canScroll(n) && share(at()) > .03 && inView(r, clip)) { flush(); push(`(a box that scrolls by itself, ${n.scrollTop + n.clientHeight >= n.scrollHeight - 5 ? 'at its end' : 'more below'}: click inside it, then press pagedown or pageup)`, n); }
        if (!inline) flush();
        const h = /^H([1-6])$/.exec(tag); if (h) buf += '#'.repeat(+h[1]) + ' ';
        if (tag === 'TD' || tag === 'TH') buf += ' | '; else if (tag === 'BR') buf += c.pre ? '\x01' : ' ';
        const inner = st.overflowX !== 'visible' && !inline && tag !== 'BODY' && tag !== 'HTML' ? cross(at(), clip) : clip;
        const k = { ...c, shown, mute, clip: inner, pos: st.position !== 'static' || st.transform !== 'none' ? inner : c.pos, pre: /^(pre|break)/.test(st.whiteSpace), pointer: st.cursor === 'pointer' };
        if (n.shadowRoot) watch(n.shadowRoot);
        for (const x of n.shadowRoot ? n.shadowRoot.childNodes : tag === 'SLOT' && n.assignedNodes().length ? n.assignedNodes() : n.childNodes) visit(x, k);
        if (!inline && tag !== 'TD' && tag !== 'TH') flush();
      }
    }
    if (document.body) visit(document.body, { clip: view, pos: view, view, ox: 0, oy: 0, shown: true });
    flush();
    if (behind) page.lines.unshift({ s: `(${behind} controls of the page are behind "${coverName(wall)}": close or accept that first)`, path: [] });
    const more = { s: '(more on this screen is not listed)', path: [] };
    if (page.cut) page.lines.push(more); if (top.cut) top.lines.push(more);
    const lines = top.lines.length && page.lines.length ? [{ s: 'ON TOP OF THE PAGE:', path: [] }, ...top.lines, { s: 'PAGE:', path: [] }, ...page.lines] : [...top.lines, ...page.lines];
    return { lines, controls, foreign, pictures };
  }

  // ── scrolling ──
  const canScroll = e => e.scrollHeight > e.clientHeight + 40 && e.clientHeight > 80 && /auto|scroll/.test(css(e).overflowY);
  const root = () => document.scrollingElement || document.documentElement;
  const boxes = () => [...document.querySelectorAll('*')].filter(e => e !== root() && canScroll(e) && visible(e)).sort((a, b) => share(rect(b)) - share(rect(a)));
  function big() { // the element that scrolls the main content
    const d = root(), locked = /hidden|clip/.test(css(document.documentElement).overflowY + (document.body ? css(document.body).overflowY : '')); let e = deepHit(document, innerWidth / 2, innerHeight / 2), over = false;
    while (e && !(e !== d && canScroll(e))) e = up(e);
    for (let a = e; a; a = up(a)) if (css(a).position === 'fixed' || a.matches(MODAL)) over = true;
    if (d.scrollHeight > innerHeight + 40 && !locked && !(e && (over || share(rect(e)) > .6))) return d;
    return e || boxes()[0] || d;
  }

  const core = s => s.replace(/(" = "|" ?\()[^]*/, '"').replace(/\s*\d+/g, '');                    // what a control is, without its value, state and counters

  window.__agent = {
    // Answers when the last input has changed something and that is drawn, at the latest after ms. A new page first gets up to parse ms to be read in.
    reacted(ms, parse) { return new Promise(done => {
      const drawn = () => { waiting = null; clearTimeout(timer); const t = setTimeout(done, 50); requestAnimationFrame(() => requestAnimationFrame(() => { clearTimeout(t); done(); })); };
      const timer = setTimeout(drawn, document.readyState === 'loading' ? Math.max(ms, parse) : ms);
      if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', drawn); else if (effects !== before) drawn(); else waiting = drawn;
    }); },
    sinceLook() { before = seen; },                                                          // reacted() then answers to any change after the last look
    look() {
      shown.clear(); seen = effects; looked = true;
      const o = outline(false, 7000), s = big(), screen = s === root() ? innerHeight : s.clientHeight, below = Math.max(0, s.scrollHeight - s.scrollTop - screen);
      return { url: location.href, title: document.title, text: o.lines.map(l => { const m = /^\[(\d+)\] ([^]*)/.exec(l.s); if (m) shown.set(+m[1], core(m[2])); return l.s; }).join('\n'), loading: document.readyState === 'loading', controls: o.controls, pictures: o.pictures + o.foreign, captcha: captchas().some(e => inView(rect(e))) || /\/sorry\/index/.test(location.href),
        above: Math.round(s.scrollTop / screen * 10) / 10, below: Math.round(below / screen * 10) / 10, w: innerWidth, h: innerHeight, dpr: devicePixelRatio };
    },
    captchaAt(x, y) { return captchas().map(rect).some(r => x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h); },
    captchaFocused() { const a = document.activeElement; return !!a && captchas().some(c => within(a, c)); },
    // The agent's own cursor. Lives outside <body>, lets clicks through, and is hidden while pictures are taken.
    // While the window is minimised: links to a new tab are handed to the agent, which opens them without Chrome coming out of the taskbar.
    quiet() { wanted.length = 0; quiet = performance.now() + 1500; },
    wanted() { return wanted.splice(0); },
    cursor(x, y) {
      let c = window.__agentCursor;
      if (!c || !c.isConnected) {
        c = window.__agentCursor = document.createElement('agent-cursor'); c.style.cssText = 'position:fixed;left:0;top:0;z-index:2147483647;pointer-events:none;transition:transform .18s ease-out';
        const add = (to, tag, a, text) => { const e = document.createElementNS('http://www.w3.org/2000/svg', tag); for (const k in a) e.setAttribute(k, a[k]); if (text) e.textContent = text; to.appendChild(e); return e; };   // no innerHTML: some sites forbid it
        const s = add(c.attachShadow({ mode: 'closed' }), 'svg', { width: 96, height: 44 });
        add(s, 'path', { d: 'M2 2v22l6-5 4 9 4-2-4-9h8z', fill: '#7c5cff', stroke: '#fff', 'stroke-width': 1.5 }); add(s, 'rect', { x: 22, y: 24, width: 58, height: 17, rx: 4, fill: '#7c5cff' });
        add(s, 'text', { x: 51, y: 36, 'font-family': 'Segoe UI', 'font-size': 11, fill: '#fff', 'text-anchor': 'middle' }, 'MiniCPM');
        document.documentElement.appendChild(c);
      }
      c.style.display = ''; c.style.transform = `translate(${x - 2}px,${y - 2}px)`;
    },
    hideCursor(on) { if (window.__agentCursor) window.__agentCursor.style.display = on ? 'none' : ''; },
    looked() { return looked; },
    read() { looked = true; return outline(true, 400000).lines.map(l => l.s).join('\n'); },
    count() { let n = mutations; for (const f of document.querySelectorAll('iframe')) try { n += f.contentWindow.__agent?.count() || 0; } catch {} return n; },
    pulse() {
      const moving = document.getAnimations().filter(a => { const t = a.effect?.getComputedTiming(); return a.playState === 'running' && a.effect?.target !== window.__agentCursor && t && t.endTime - (t.localTime || 0) < 1000; }).length;
      return [location.href, document.readyState, this.count(), moving ? 'moving' : ''].join(' ');
    },
    takeInvalid() { return invalid.splice(0).slice(0, 5); },
    // For press(): did the text change, leaving out what changes on its own? And where is that?
    snap() { const old = snapshot; snapshot = outline(false, 7000).lines; const n = new Set(noise()), of = l => l.filter(x => !x.path.some(e => n.has(e))).map(x => x.s).join('\n'); return { url: location.href, changed: !old || of(old) !== of(snapshot), mutations, noise: this.noise() }; },
    idle(on) { idle = on; if (on) snapshot = null; },
    noise() {
      const moving = document.getAnimations().filter(a => a.playState === 'running' && a.effect?.target && a.effect.target !== window.__agentCursor && a.effect.getComputedTiming().endTime === Infinity).map(a => a.effect.target), videos = [...document.querySelectorAll('video')].filter(v => !v.paused);
      return [...noise(), ...moving, ...videos].map(rect).filter(r => inView(r) && share(r) < .33).map(r => [r.x, r.y, r.w, r.h]);
    },
    // Where to click a control, after bringing it into view. Reports what covers it, if anything.
    locate(id) {
      if (!looked) return { error: 'new page' };                                               // its numbers start at 1 again and mean other controls
      const e = get(id); if (!e) return { error: 'gone' };
      const f = field(e), win = e.ownerDocument.defaultView, label = describe(e).replace(/^\[\d+\] /, ''); if (f.matches(':disabled')) return { error: 'disabled' };
      if (shown.has(id) && shown.get(id) !== core(label) && !moves(e)) { shown.set(id, core(label)); return { error: 'changed', label }; }
      let cover = null;
      const spot = () => {
        const o = offset(e.ownerDocument), lines = [...e.getClientRects()].filter(r => r.width > 1 && r.height > 1); if (!lines.length) { const b = box(e); if (b.width > 1 && b.height > 1) lines.push(b); }
        let soft = null;
        for (const l of lines.slice(0, 4)) {
          const x0 = Math.max(l.left, 0), y0 = Math.max(l.top, 0), w = Math.min(l.right, win.innerWidth) - x0, h = Math.min(l.bottom, win.innerHeight) - y0; if (w < 1 || h < 1) continue;
          for (const [fx, fy] of [[.5, .5], [.25, .5], [.75, .5], [.5, .2], [.5, .8], [.05, .5]]) {
            const x = x0 + w * fx, y = y0 + h * fy, hit = blocker(e, x, y); if (hit === undefined) continue;
            const c = hit && coverOf(hit, e), p = { x: x + o.x, y: y + o.y }; if (!hit) return p; if (!c) soft = soft || p; else cover = c;
          }
        }
        return cover ? null : soft;                                                          // soft: only its own container is there (pointer-events:none)
      };
      const r = rect(e); if (r.w < 1 || r.h < 1) return { error: 'hidden' };
      const centre = () => e.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
      if (r.y < 0 || r.x < 0 || r.y + Math.min(r.h, 40) > innerHeight || r.x + Math.min(r.w, 40) > innerWidth) centre();
      let p = spot(); if (!p) { cover = null; centre(); p = spot(); }                          // from under a sticky header
      if (!p) return cover ? { error: 'covered', by: coverName(cover), label } : { error: 'hidden' };
      return { ...p, label, kind: kind(e), type: f.type === 'submit' && !f.form ? 'button' : f.type || '', editable: editable(f) };
    },
    // Before typing: selects the text of the field that has the focus after the click. A click can open another field than the one clicked.
    ready(id, append, secret) {
      let e = get(id), a = document.activeElement; while (a && (a.shadowRoot?.activeElement || a.tagName === 'IFRAME' && a.contentDocument)) a = a.shadowRoot?.activeElement || a.contentDocument.activeElement;
      if (a && a !== e && (editable(a) || a.tagName === 'BODY' && a.isContentEditable) && !(e && e.isContentEditable && e.contains(a))) e = a;
      if (!e) return { error: 'gone' }; if (!editable(e)) return { error: 'not a text field' }; if (e.type === 'password' && !secret) return { error: 'password' }; if (e.readOnly || e.disabled) return { error: 'read-only' };
      if (e !== a) e.focus();
      if (!e.isContentEditable) { if (!append) e.select(); else try { e.setSelectionRange(e.value.length, e.value.length); } catch {} }
      return { id: idOf(e), rich: e.isContentEditable, secret: e.type === 'password' };
    },
    set(id, v) { const e = get(id); if (!e) return; Object.getOwnPropertyDescriptor(e.ownerDocument.defaultView.HTMLInputElement.prototype, 'value').set.call(e, v); for (const t of ['input', 'change']) e.dispatchEvent(new Event(t, { bubbles: true })); },
    value(id) { const e = get(id); return e ? (e.isContentEditable ? e.innerText : e.value ?? '') : null; },
    state(id) { const e = get(id); return e ? state(e).replace(' (focused)', '') : ''; },
    choose(id, text) {
      if (!looked) return { error: 'another page has come in. Look at the current screen' };
      const e = get(id); if (!e) return { error: 'this list is no longer on the page. Use a number from the current screen' }; if (e.tagName !== 'SELECT') return { error: 'not a list; click it and then click the option' }; if (e.matches(':disabled')) return { error: 'this list is disabled right now' };
      const t = clean(text, 999).toLowerCase(), all = [...e.options], is = f => all.find(o => f(clean(o.text, 999).toLowerCase(), o.value.toLowerCase())), o = is((a, v) => a === t || v === t) || t && (is(a => a.startsWith(t)) || is(a => a.includes(t)));
      if (!o || o.disabled) return { error: `${o ? 'this option is disabled' : 'no such option'}. Options: ` + all.filter(o => !o.disabled).slice(0, 40).map(o => clean(o.text, 40)).join(' | ') };
      if (e.multiple) o.selected = true; else e.selectedIndex = o.index;
      for (const t of ['input', 'change']) e.dispatchEvent(new Event(t, { bubbles: true })); return { ok: o.text.trim() };
    },
    scroll(dir, pages) { // 1: moved, 2: moved a smaller box, 0: at the end
      const go = s => {
        const b = [s.scrollTop, s.scrollLeft].join(), d = pages * .85, h = s === root() ? innerHeight : s.clientHeight, behavior = 'instant';
        if (dir === 'top' || dir === 'bottom') s.scrollTo({ top: dir === 'top' ? 0 : s.scrollHeight, behavior }); else s.scrollBy({ top: ({ down: 1, up: -1 }[dir] || 0) * h * d, left: ({ right: 1, left: -1 }[dir] || 0) * s.clientWidth * d, behavior });
        return [s.scrollTop, s.scrollLeft].join() !== b;
      };
      const s = big(); if (go(s)) return 1;
      return boxes().some(e => e !== s && share(rect(e)) > .15 && go(e)) ? 2 : 0;
    },
  };
})();
