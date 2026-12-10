"""The JavaScript Sidelight runs in each frame of the application page (in an isolated world of its own, so the
page's scripts can't change how it works): it reads the form's fields and fills them in.

Each field it reads is tagged ``data-sidelight-field="f<n>"`` (radio buttons and checkboxes of a group also get
``data-sidelight-option="<index>"``), so filling it later, or reading back what the user typed there, finds the
same element. Values are set the way React and similar frameworks notice (the native value setter, then input and
change events); pickers that aren't native ``<select>`` boxes (ARIA comboboxes such as react-select) are opened,
read and picked from like a person would.

Filling never submits: while Sidelight fills, a guard cancels form submission and clicks on submit, apply, next and
continue buttons (it switches itself off after a while, should Sidelight not get to switch it off).
"""

from __future__ import annotations

LIBRARY = r"""
(() => {
  const VERSION = 6;
  if (globalThis.__sidelightApply && globalThis.__sidelightApply.version === VERSION) return 'ready';
  const ATTR = 'data-sidelight-field';
  const OPTION = 'data-sidelight-option';
  const CONTROLS = 'input, select, textarea, [role="combobox"]';
  const TEXT_TYPES = {'': 'text', text: 'text', search: 'text', email: 'email', tel: 'tel', url: 'url', number: 'number', date: 'date'};
  const SKIP_TYPES = /^(password|hidden|submit|button|reset|image|color|range|time|month|week|datetime-local)$/;
  const SKIP_ROLES = /^(listbox|option|log|status|alert|tooltip|menu|dialog)$/;
  const PLACEHOLDER = /^(select|choose|pick|please (select|choose)|start typing|type to search|search)\b.{0,40}$|^-+$|^—$/i;
  const GENERIC_FILE = /^(attach|upload|choose|browse|select|add|drop)\b.{0,30}$/i;
  const SUBMIT_WORDS = /\b(submit|apply|send|next|continue|finish|complete|review)\b/i;
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const clean = (s) => String(s == null ? '' : s).replace(/[\s\u00a0\u200b]+/g, ' ').trim();
  const norm = (s) => clean(s).toLowerCase();
  const stripStar = (s) => clean(clean(s).replace(/\s*\*+\s*$/, '').replace(/^\*+\s*/, ''));

  function textOf(root) {
    if (!root) return '';
    const parts = [];
    const walk = (node) => {
      for (const child of node.childNodes) {
        if (child.nodeType === Node.TEXT_NODE) { parts.push(child.nodeValue); continue; }
        if (child.nodeType !== Node.ELEMENT_NODE) continue;
        const tag = child.localName;
        if (/^(script|style|noscript|template|select|textarea|input|svg)$/.test(tag) || child.hidden) continue;
        const role = child.getAttribute('role');
        if (role && SKIP_ROLES.test(role)) continue;
        const live = child.getAttribute('aria-live');
        if (live && live !== 'off') continue;
        const block = /^(p|div|li|br|tr|td|h[1-6]|section|ul|ol|dd|dt|legend|label)$/.test(tag);
        if (block) parts.push(' ');
        walk(child);
        if (block) parts.push(' ');
      }
    };
    walk(root);
    return clean(parts.join(''));
  }

  function shown(el) {
    if (!el || !el.isConnected || el.nodeType !== Node.ELEMENT_NODE) return false;
    if (typeof el.checkVisibility === 'function' && !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return false;
    const style = getComputedStyle(el);
    return style.visibility !== 'hidden' && style.visibility !== 'collapse' && style.display !== 'none';
  }
  const laidOut = (el) => !!el && el.isConnected && el.getClientRects().length > 0;
  const locked = (el) => !!(el.disabled || el.getAttribute('aria-disabled') === 'true' || el.closest('fieldset[disabled]'));
  const all = (id) => [...document.querySelectorAll('[' + ATTR + '="' + id + '"]')];
  const one = (id) => document.querySelector('[' + ATTR + '="' + id + '"]');

  function byIds(el, attr) {
    const value = el.getAttribute(attr);
    if (!value) return '';
    return clean(value.split(/\s+/).map((ref) => {
      const node = ref ? document.getElementById(ref) : null;
      return node && node !== el ? textOf(node) : '';
    }).join(' '));
  }
  function ownLabels(el) {
    let labels = [];
    try { labels = el.labels ? [...el.labels] : []; } catch (e) { labels = []; }
    return clean(labels.map(textOf).join(' '));
  }
  function precedingText(el) {
    let node = el;
    for (let depth = 0; depth < 5 && node && node.parentElement; depth++) {
      for (let sib = node.previousElementSibling; sib; sib = sib.previousElementSibling) {
        if (sib.matches(CONTROLS) || sib.querySelector(CONTROLS)) return '';
        const text = textOf(sib);
        if (text) return text.slice(0, 300);
      }
      node = node.parentElement;
      if (/^(form|body)$/.test(node.localName)) break;
    }
    return '';
  }
  function groupLabel(el) {
    for (let node = el.parentElement, depth = 0; node && depth < 8; node = node.parentElement, depth++) {
      if (node.localName === 'fieldset') {
        const legend = [...node.children].find((child) => child.localName === 'legend');
        const text = legend ? textOf(legend) : '';
        if (text) return text;
      }
      const role = node.getAttribute('role');
      if (role === 'radiogroup' || role === 'group') {
        const text = byIds(node, 'aria-labelledby') || clean(node.getAttribute('aria-label'));
        if (text) return text;
      }
      if (/^(form|body)$/.test(node.localName)) break;
    }
    return '';
  }
  function labelOf(el) {
    return byIds(el, 'aria-labelledby') || ownLabels(el) || clean(el.getAttribute('aria-label'))
      || clean(el.getAttribute('placeholder')) || clean(el.getAttribute('title')) || precedingText(el);
  }
  function optionLabel(input) {
    const named = byIds(input, 'aria-labelledby') || ownLabels(input) || clean(input.getAttribute('aria-label'));
    if (named) return stripStar(named);
    // No label: the text beside it, when its container holds nothing else to fill in; else a value that says
    // something (never a checkbox's default "on").
    const parent = input.parentElement;
    if (parent && parent.querySelectorAll(CONTROLS).length === 1) {
      const text = textOf(parent);
      if (text && text.length <= 300) return stripStar(text);
    }
    const value = clean(input.value);
    return /[a-z]{2}/i.test(value) && value.toLowerCase() !== 'on' ? value : '';
  }
  function commonAncestor(nodes) {
    let node = nodes[0];
    while (node && !nodes.every((other) => node.contains(other))) node = node.parentElement;
    return node || nodes[0];
  }

  function kindOf(el) {
    const tag = el.localName;
    if (tag === 'select') return el.multiple ? '' : 'select';
    if (el.getAttribute('role') === 'combobox') return 'combobox';
    if (tag === 'textarea') return 'textarea';
    if (tag !== 'input') return '';
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (type === 'radio' || type === 'checkbox' || type === 'file') return type;
    return TEXT_TYPES[type] || '';
  }
  const placeholderOption = (option) => !option.value && (!clean(option.textContent) || PLACEHOLDER.test(clean(option.textContent)));
  function selectValue(el) {
    const option = el.selectedIndex >= 0 ? el.options[el.selectedIndex] : null;
    return option && !placeholderOption(option) ? clean(option.textContent) : '';
  }
  function comboControl(el) {
    // The box that shows a combobox's value: the input's nearest container with text, short of its label.
    let node = el;
    for (let i = 0; i < 4 && node.parentElement; i++) {
      const parent = node.parentElement;
      if (parent.querySelector('label, legend') || parent.querySelectorAll('[role="combobox"]').length > 1
          || /^(form|body|fieldset)$/.test(parent.localName)) break;
      node = parent;
      if (textOf(node)) return node;
    }
    return node;
  }
  function comboDisplay(el) {
    const control = comboControl(el);
    let text = control !== el ? textOf(control) : '';
    if (!text) text = el.localName === 'input' || el.localName === 'textarea' ? clean(el.value) : textOf(el);
    return PLACEHOLDER.test(text) ? '' : text;
  }
  function valueOf(el, kind, peers) {
    switch (kind) {
      case 'select': return selectValue(el);
      case 'radio': { const on = peers.find((p) => p.checked); return on ? optionLabel(on) : ''; }
      case 'checkbox': return el.checked ? 'Yes' : '';
      case 'checkboxes': return peers.filter((p) => p.checked).map(optionLabel);
      case 'combobox': return comboDisplay(el);
      case 'file': return el.files && el.files.length ? [...el.files].map((f) => f.name).join(', ') : '';
      default: return el.value || '';
    }
  }

  function key(el, name) {
    const codes = {ArrowDown: 40, Escape: 27, Enter: 13};
    const init = {key: name, code: name, keyCode: codes[name] || 0, which: codes[name] || 0, bubbles: true,
                  cancelable: true, composed: true, view: window};
    el.dispatchEvent(new KeyboardEvent('keydown', init));
    el.dispatchEvent(new KeyboardEvent('keyup', init));
  }
  function press(el) {
    const rect = el.getBoundingClientRect();
    const base = {bubbles: true, cancelable: true, composed: true, view: window, button: 0,
                  clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2};
    const pointer = {pointerId: 1, pointerType: 'mouse', isPrimary: true};
    if (typeof PointerEvent === 'function') el.dispatchEvent(new PointerEvent('pointerdown', {...base, ...pointer, buttons: 1}));
    el.dispatchEvent(new MouseEvent('mousedown', {...base, buttons: 1}));
    if (typeof PointerEvent === 'function') el.dispatchEvent(new PointerEvent('pointerup', {...base, ...pointer, buttons: 0}));
    el.dispatchEvent(new MouseEvent('mouseup', {...base, buttons: 0}));
    el.dispatchEvent(new MouseEvent('click', {...base, buttons: 0}));
  }
  function fire(el, type) { el.dispatchEvent(new Event(type, {bubbles: true})); }
  function setNative(el, value) {
    const proto = el.localName === 'textarea' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
  }

  function documentOptions() {
    return [...document.querySelectorAll('[role="option"]')].filter((o) => shown(o) && !locked(o));
  }
  function comboOptions(el, before) {
    const refs = clean([el.getAttribute('aria-controls'), el.getAttribute('aria-owns')].join(' ')).split(' ').filter(Boolean);
    const boxes = refs.map((ref) => document.getElementById(ref)).filter(Boolean);
    let options = boxes.flatMap((box) => box.getAttribute('role') === 'option' ? [box] : [...box.querySelectorAll('[role="option"]')]);
    options = options.filter((o) => shown(o) && !locked(o));
    if (!options.length) options = documentOptions().filter((o) => !before || !before.has(o));
    return options;
  }
  function bestOption(options, wanted) {
    const want = norm(wanted);
    if (!want) return null;
    const texts = options.map((o) => norm(textOf(o)));
    let index = texts.indexOf(want);
    if (index < 0) {
      const escaped = want.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      const word = new RegExp('(^|\\W)' + escaped + '($|\\W)');
      let best = -1;
      texts.forEach((text, i) => { if (word.test(text) && (best < 0 || text.length < texts[best].length)) best = i; });
      index = best;
    }
    return index >= 0 ? options[index] : null;
  }
  const same = (shownText, chosen) => !!norm(chosen) && (norm(shownText) === norm(chosen) || norm(shownText).includes(norm(chosen)));

  async function readOptions(el) {
    const before = new Set(documentOptions());
    const wasOpen = el.getAttribute('aria-expanded') === 'true';
    if (!wasOpen) key(el, 'ArrowDown');
    await sleep(200);
    let options = comboOptions(el, before);
    let pressed = false;
    if (!options.length && !wasOpen) {
      press(el);
      pressed = true;
      await sleep(250);
      options = comboOptions(el, before);
    }
    const texts = [...new Set(options.map(textOf).filter(Boolean))].slice(0, 300);
    if (!wasOpen) {
      key(el, 'Escape');
      await sleep(80);
      if (pressed && document.activeElement === el) el.blur();
    }
    return texts;
  }

  async function extract(start, maxText, readChoices) {
    for (const old of document.querySelectorAll('[' + ATTR + ']')) { old.removeAttribute(ATTR); old.removeAttribute(OPTION); }
    let next = start;
    const fields = [];
    const seen = new Set();
    const comboboxes = [];
    for (const found of document.querySelectorAll(CONTROLS)) {
      if (seen.has(found)) continue;
      seen.add(found);
      let el = found;
      const kind = kindOf(el);
      if (!kind) continue;
      if (kind === 'combobox' && el.localName !== 'input' && el.localName !== 'textarea') {
        const inner = el.querySelector('input:not([type="hidden"]), textarea');
        if (inner) { seen.add(inner); el = inner; }
      }
      const type = (el.getAttribute('type') || '').toLowerCase();
      if (el.localName === 'input' && SKIP_TYPES.test(type)) continue;
      if (locked(el) || el.getAttribute('aria-hidden') === 'true' && kind !== 'file') continue;
      if (el.readOnly && !/^(combobox|select|radio|checkbox|file)$/.test(kind)) continue;
      let field = null;
      if (kind === 'radio' || kind === 'checkbox') {
        const peers = el.name
          ? [...document.querySelectorAll('input[type="' + kind + '"]')].filter((p) => p.name === el.name && p.form === el.form && !locked(p))
          : [el];
        peers.forEach((p) => seen.add(p));
        const visible = peers.filter((p) => shown(p) || shown(p.parentElement) || [...(p.labels || [])].some(shown));
        if (!visible.length) continue;
        const id = 'f' + next++;
        visible.forEach((p, index) => { p.setAttribute(ATTR, id); p.setAttribute(OPTION, String(index)); });
        if (kind === 'radio' || visible.length > 1) {
          const raw = groupLabel(el) || precedingText(commonAncestor(visible)) || labelOf(el);
          field = {id, kind: kind === 'radio' ? 'radio' : 'checkboxes', label: stripStar(raw), group: '',
                   options: visible.map(optionLabel),
                   required: visible.some((p) => p.required) || /\*\s*$/.test(raw),
                   value: valueOf(el, kind === 'radio' ? 'radio' : 'checkboxes', visible)};
        } else {
          const raw = optionLabel(el) || labelOf(el);
          field = {id, kind: 'checkbox', label: stripStar(raw), group: groupLabel(el), options: ['Yes', 'No'],
                   required: el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test(raw),
                   value: el.checked ? 'Yes' : ''};
        }
      } else {
        const visible = kind === 'file' ? laidOut(el) || shown(el.parentElement)
          : kind === 'combobox' ? shown(el) || shown(el.parentElement) || shown(el.parentElement && el.parentElement.parentElement)
          : shown(el);
        if (!visible) continue;
        const id = 'f' + next++;
        el.setAttribute(ATTR, id);
        let raw = labelOf(el) || (el !== found ? labelOf(found) : '') || groupLabel(el);
        if (kind === 'file' && (!raw || GENERIC_FILE.test(raw))) raw = groupLabel(el) || precedingText(el) || raw;
        field = {id, kind, label: stripStar(raw), group: groupLabel(el), options: [],
                 required: !!el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test(raw),
                 value: valueOf(el, kind, [el])};
        if (kind === 'select') {
          field.options = [...el.options].filter((o) => !o.disabled && !placeholderOption(o)).map((o) => clean(o.textContent)).filter(Boolean);
        }
        if (kind === 'combobox') comboboxes.push([el, field]);
      }
      Object.assign(field, {
        name: el.getAttribute('name') || '', element_id: el.id || '',
        autocomplete: el.getAttribute('autocomplete') || '', placeholder: clean(el.getAttribute('placeholder')),
        max_length: el.maxLength > 0 ? el.maxLength : 0, accept: el.getAttribute('accept') || '',
        typeable: (el.localName === 'input' || el.localName === 'textarea') && !el.readOnly && el.getAttribute('aria-readonly') !== 'true',
      });
      fields.push(field);
    }
    if (readChoices) {
      for (const [el, field] of comboboxes) field.options = await readOptions(el);
    }
    const body = document.body;
    const text = body ? body.innerText.replace(/[ \t\u00a0]+/g, ' ').replace(/\s*\n\s*/g, '\n').trim().slice(0, maxText) : '';
    return {url: location.href, title: document.title, text, fields, next};
  }

  function values(kinds) {
    const out = {};
    for (const [id, kind] of Object.entries(kinds)) {
      const nodes = all(id);
      if (nodes.length) out[id] = valueOf(nodes[0], kind, nodes);
    }
    return out;
  }
  function has(ids) { return ids.filter((id) => !!one(id)); }

  function setText(id, value) {
    const el = one(id);
    if (!el) return {ok: false, why: 'gone'};
    if (locked(el) || el.readOnly) return {ok: false, why: 'locked'};
    let text = String(value);
    if (el.maxLength > 0 && text.length > el.maxLength) text = text.slice(0, el.maxLength);
    el.scrollIntoView({block: 'center', inline: 'nearest'});
    el.focus();
    setNative(el, text);
    fire(el, 'input');
    fire(el, 'change');
    el.blur();
    return {ok: el.value === text, value: el.value};
  }
  function setSelect(id, wanted) {
    const el = one(id);
    if (!el) return {ok: false, why: 'gone'};
    const want = norm(wanted);
    const options = [...el.options].filter((o) => !o.disabled);
    const option = options.find((o) => norm(o.textContent) === want) || options.find((o) => norm(o.value) === want);
    if (!option) return {ok: false, why: 'no such option'};
    el.scrollIntoView({block: 'center', inline: 'nearest'});
    el.focus();
    el.selectedIndex = option.index;
    fire(el, 'input');
    fire(el, 'change');
    el.blur();
    return {ok: el.selectedIndex === option.index, value: selectValue(el)};
  }
  function setRadio(id, wanted) {
    const nodes = all(id);
    if (!nodes.length) return {ok: false, why: 'gone'};
    const target = nodes.find((p) => norm(optionLabel(p)) === norm(wanted));
    if (!target) return {ok: false, why: 'no such option'};
    if (!target.checked) { (shown(target) ? target : target.parentElement || target).scrollIntoView({block: 'center'}); target.click(); }
    return {ok: target.checked, value: optionLabel(target)};
  }
  function setChecks(id, wanted) {
    const nodes = all(id);
    if (!nodes.length) return {ok: false, why: 'gone'};
    const want = new Set(wanted.map(norm));
    for (const p of nodes) {
      const on = nodes.length === 1 ? want.has('yes') : want.has(norm(optionLabel(p)));
      if (p.checked !== on) p.click();
    }
    const ok = nodes.every((p) => p.checked === (nodes.length === 1 ? want.has('yes') : want.has(norm(optionLabel(p)))));
    return {ok, value: nodes.length === 1 ? (nodes[0].checked ? 'Yes' : '') : nodes.filter((p) => p.checked).map(optionLabel)};
  }

  function comboStart(id) {
    const el = one(id);
    if (!el) return {ok: false, why: 'gone'};
    el.scrollIntoView({block: 'center', inline: 'nearest'});
    el.focus();
    const typeable = (el.localName === 'input' || el.localName === 'textarea') && !el.readOnly && el.getAttribute('aria-readonly') !== 'true';
    if (typeable && el.value) { setNative(el, ''); fire(el, 'input'); }
    if (!typeable) {
      key(el, 'ArrowDown');
      if (el.getAttribute('aria-expanded') !== 'true') press(el);
    }
    return {ok: true, typeable, focused: document.activeElement === el};
  }
  function comboFind(id, wanted) {
    const el = one(id);
    if (!el) return {found: false, options: []};
    const options = comboOptions(el, null);
    return {found: !!bestOption(options, wanted), options: options.map(textOf).filter(Boolean).slice(0, 12)};
  }
  async function comboPick(id, wanted) {
    const el = one(id);
    if (!el) return {ok: false, why: 'gone'};
    const option = bestOption(comboOptions(el, null), wanted);
    if (!option) return {ok: false, why: 'no such option'};
    const chosen = textOf(option);
    const active = el.getAttribute('aria-activedescendant');
    const highlighted = !!active && document.getElementById(active) === option;
    press(option);
    await sleep(150);
    let value = comboDisplay(el);
    if (!same(value, chosen) && highlighted && el.getAttribute('aria-expanded') === 'true') {
      key(el, 'Enter');  // a synthetic key: it can pick the highlighted option, it can't submit the form
      await sleep(150);
      value = comboDisplay(el);
    }
    return {ok: same(value, chosen), value, chosen};
  }
  async function comboDone(id, clear) {
    const el = one(id);
    if (!el) return {ok: false};
    if (clear && (el.localName === 'input' || el.localName === 'textarea') && el.value) { setNative(el, ''); fire(el, 'input'); }
    if (el.getAttribute('aria-expanded') === 'true') { key(el, 'Escape'); await sleep(60); }
    if (document.activeElement === el) el.blur();
    return {ok: true, value: comboDisplay(el)};
  }
  function fileInfo(id) {
    const el = one(id);
    return {exists: !!el, names: el && el.files ? [...el.files].map((f) => f.name) : []};
  }
  // A file sent as its bytes (base64, in chunks), when the browser won't hand the page a file from disk.
  const chunks = {};
  function fileChunk(id, index, data) { (chunks[id] = chunks[id] || [])[index] = data; return true; }
  function fileSet(id, name, type) {
    const parts = chunks[id] || [];
    delete chunks[id];
    const el = one(id);
    if (!el) return {ok: false, why: 'gone'};
    const bytes = parts.map((b64) => Uint8Array.from(atob(b64), (c) => c.charCodeAt(0)));
    const transfer = new DataTransfer();
    transfer.items.add(new File(bytes, name, {type: type || 'application/octet-stream', lastModified: Date.now()}));
    el.files = transfer.files;
    fire(el, 'input');
    fire(el, 'change');
    return {ok: !!(el.files && el.files.length && el.files[0].name === name)};
  }
  function pageShows(text) { return !!document.body && document.body.innerText.includes(text); }

  function outlineTarget(nodes) {
    let el = nodes.length > 1 ? commonAncestor(nodes) : nodes[0];
    if (el.getAttribute('role') === 'combobox') el = comboControl(el);
    for (let i = 0; i < 5 && el && !shown(el); i++) el = el.parentElement;
    return el || nodes[0];
  }
  function paint(el, color) {
    el.style.setProperty('outline', '2px solid ' + color, 'important');
    el.style.setProperty('outline-offset', '2px', 'important');
  }
  function mark(filled, needed, scrollTo) {
    for (const id of filled) { const nodes = all(id); if (nodes.length) paint(outlineTarget(nodes), 'rgba(46, 160, 67, 0.85)'); }
    for (const id of needed) { const nodes = all(id); if (nodes.length) paint(outlineTarget(nodes), 'rgba(219, 140, 0, 0.95)'); }
    const target = scrollTo ? all(scrollTo) : [];
    if (target.length) { outlineTarget(target).scrollIntoView({block: 'center', inline: 'nearest'}); return true; }
    return false;
  }

  let guardUntil = 0;
  let guarded = false;
  function block(event) {
    if (Date.now() > guardUntil) return;
    if (event.type === 'submit') { event.preventDefault(); event.stopImmediatePropagation(); return; }
    const target = event.target && event.target.closest
      ? event.target.closest('button, input[type="submit"], input[type="image"], [role="button"], a[href]') : null;
    if (!target) return;
    const type = (target.getAttribute('type') || '').toLowerCase();
    const submits = target.localName === 'input' || (target.localName === 'button' && type !== 'button' && type !== 'reset' && !!target.form);
    const words = SUBMIT_WORDS.test([textOf(target), target.getAttribute('aria-label') || '', target.value || ''].join(' '));
    if (submits || words) { event.preventDefault(); event.stopImmediatePropagation(); }
  }
  function guard(on, ms) {
    if (!guarded) {
      window.addEventListener('submit', block, true);
      window.addEventListener('click', block, true);
      guarded = true;
    }
    guardUntil = on ? Date.now() + (ms || 30000) : 0;
    return true;
  }

  globalThis.__sidelightApply = {
    version: VERSION, extract, values, has, setText, setSelect, setRadio, setChecks, comboStart, comboFind,
    comboPick, comboDone, fileInfo, fileChunk, fileSet, pageShows, mark, guard, element: one,
  };
  return 'installed';
})()
"""
