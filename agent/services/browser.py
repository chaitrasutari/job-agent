"""The browser: read a form, fill it, and (only when told) press Submit once.

It uses an ordinary Chromium and never solves CAPTCHAs, logs in or hides that it is automated.
"""
import re
import time
from contextlib import contextmanager
from urllib.parse import urlparse

from django.conf import settings

HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com")
CONFIRMED = re.compile(r"thank(s| you) for (applying|your (application|interest|submission))|application (has been |was |is )?"
                       r"(successfully )?(submitted|received)|(we.{0,4}ve|we have) received your application|successfully submitted", re.I)
ALREADY = re.compile(r"already applied|previously applied|already submitted", re.I)
CLOSED = re.compile(r"no longer (accepting|available|open|active)|(job|position|posting|role).{0,30}(has been filled|is closed|not found)"
                    r"|page (was )?not found|couldn.t find (this|that|anything)", re.I)
INVALID = re.compile(r"is required|this field is required|please (complete|enter|select|fill)|missing entry|needs corrections", re.I)


class Blocked(Exception):
    def __init__(self, kind, reason):
        super().__init__(reason)
        self.kind, self.reason = kind, reason


SCAN = r"""() => {
  const T = e => (e ? e.innerText || e.textContent || '' : '').replace(/\s+/g, ' ').trim();
  const shown = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' && r.right > 0 && r.bottom + scrollY > 0; };
  const BOX = '.application-question,.field-wrapper,.ashby-application-form-field-entry,[class*="fieldEntry"],.file-upload,.field,[data-field]';
  const TITLE = '.application-label,.ashby-application-form-question-title,legend,label,.label,.upload-label';
  const byIds = v => v ? v.split(/\s+/).map(i => T(document.getElementById(i))).filter(Boolean).join(' ') : '';
  const label = (e, group) => {
    if (group) { const f = e.closest('fieldset,[role=radiogroup],[role=group]');
      if (f) { const t = byIds(f.getAttribute('aria-labelledby')) || T(f.querySelector('legend')) || f.getAttribute('aria-label'); if (t) return t; }
      const b = e.closest(BOX); if (b) { const t = T(b.querySelector(TITLE)); if (t) return t; } }
    const t = byIds(e.getAttribute('aria-labelledby')); if (t) return t;
    if (e.id) { const l = document.querySelector(`label[for="${CSS.escape(e.id)}"]`); if (l && T(l)) return T(l); }
    const b = e.closest(BOX); if (b) { const x = T(b.querySelector(TITLE)); if (x) return x; }
    const l = e.closest('label'); if (l && T(l)) return T(l);
    return e.getAttribute('aria-label') || e.placeholder || e.name || e.id || '';
  };
  const need = (e, text) => e.required || e.getAttribute('aria-required') === 'true' || /[*✱]/.test(text) ||
    !!(e.closest(BOX) || e).querySelector('[class*="required"]:not(input):not(select):not(textarea)');
  const optText = r => { const l = (r.id && document.querySelector(`label[for="${CSS.escape(r.id)}"]`)) || r.closest('label'); return T(l) || r.value; };
  const out = [], seen = new Set(); let n = 0;
  const mark = e => { e.setAttribute('data-ja', ++n); return n; };
  const root = document.querySelector('form#application-form,form#application_form,form.application-form,#application form,.ashby-application-form-container') || document;
  for (const e of root.querySelectorAll('input,textarea,select,button')) {
    const type = (e.type || '').toLowerCase();
    if (e.tagName === 'BUTTON') {
      const box = e.closest(BOX); if (!box || seen.has(box)) continue;
      const bs = [...box.querySelectorAll('button')].filter(b => /^(yes|no)$/i.test(T(b)));
      if (bs.length !== 2 || !shown(e)) continue;
      seen.add(box); const t = T(box.querySelector(TITLE));
      out.push({ref: 0, kind: 'buttons', label: t, required: need(bs[0], t), options: bs.map(T), refs: bs.map(mark)}); continue;
    }
    if (e.disabled || ['hidden', 'submit', 'button', 'reset', 'image', 'search'].includes(type)) continue;
    if (/captcha/i.test(e.name + e.id + e.className)) continue;
    const ybox = e.closest(BOX);
    if (type === 'checkbox' && ybox && [...ybox.querySelectorAll('button')].filter(b => /^(yes|no)$/i.test(T(b))).length === 2) continue;
    if (type === 'file') { const t = label(e, true) || label(e); out.push({ref: mark(e), kind: 'file', label: t, required: need(e, t), options: []}); continue; }
    if (type === 'radio' || type === 'checkbox') {
      const peers = e.name ? [...root.querySelectorAll(`input[type=${type}]`)].filter(x => x.name === e.name) : [e];
      if (type === 'radio' || peers.length > 1) {
        const id = type + ':' + (e.name || n); if (seen.has(id)) continue; seen.add(id);
        if (!peers.some(x => shown(x) || shown(x.closest('label') || x))) continue;
        const t = label(e, true);
        out.push({ref: 0, kind: type === 'radio' ? 'radio' : 'checkboxes', label: t, required: peers.some(x => x.required) || need(e, t), options: peers.map(optText), refs: peers.map(mark)}); continue;
      }
      if (!shown(e) && !shown(e.closest('label') || e)) continue;
      const t = optText(e) || label(e); out.push({ref: mark(e), kind: 'checkbox', label: t, required: need(e, t), options: []}); continue;
    }
    if (e.getAttribute('aria-hidden') === 'true' || e.tabIndex === -1) continue;   // helper box behind a dropdown
    if (!shown(e)) continue;   // hidden boxes are bot traps or unused; never touch them
    const t = label(e);
    if (e.tagName === 'SELECT') { out.push({ref: mark(e), kind: 'select', label: t, required: need(e, t),
        options: [...e.options].filter(o => o.value && !o.disabled).map(T)}); continue; }
    const combo = e.getAttribute('role') === 'combobox' || e.getAttribute('aria-autocomplete') === 'list';
    out.push({ref: mark(e), kind: combo ? 'combobox' : e.tagName === 'TEXTAREA' ? 'textarea' : 'text', type, label: t, required: need(e, t), options: []});
  }
  return out;
}"""

CHALLENGE = r"""() => [...document.querySelectorAll('iframe,.g-recaptcha,.h-captcha,.cf-turnstile,[data-captcha]')].some(e => {
  const r = e.getBoundingClientRect(), s = getComputedStyle(e);
  const mine = /captcha|turnstile|challenges\.cloudflare|arkoselabs|funcaptcha/i.test((e.src || '') + (e.title || '') + e.className + (e.dataset.captcha || ''));
  const badge = !!e.closest('.grecaptcha-badge') || /size=invisible/.test(e.src || '') || e.dataset.size === 'invisible';
  return mine && !badge && r.width > 60 && r.height > 50 && r.top > -500 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0';
})"""


@contextmanager
def session():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=settings.CHROMIUM_PATH)
        try:
            yield b
        finally:
            b.close()


def allowed(url):
    u = urlparse(url)
    if settings.ALLOW_DEMO_SITE and url.startswith(settings.DEMO_SITE + "/"):
        return True
    return u.scheme == "https" and any(u.hostname == h or (u.hostname or "").endswith("." + h) for h in HOSTS)


def open_form(browser, job):
    """Open the application form, or raise Blocked."""
    from playwright.sync_api import Error
    if not allowed(job.apply_url):
        raise Blocked("site", "The form is on a site this version does not support.")
    page = browser.new_context(viewport={"width": 1280, "height": 1000}, locale="en-US").new_page()
    page.set_default_timeout(15_000)
    try:
        r = page.goto(job.apply_url, wait_until="domcontentloaded", timeout=45_000)
    except Error as e:
        raise Blocked("network", f"The page did not load: {str(e).splitlines()[0]}") from e
    if r and r.status in (404, 410):
        raise Blocked("closed", "The employer closed this posting.")
    if r and r.status >= 400:
        raise Blocked("site", f"The site refused the page (error {r.status}).")
    if not allowed(page.url):
        raise Blocked("offsite", f"The form is on {urlparse(page.url).hostname}, the employer's own site, which this version does not support.")
    _wait_for_form(page)
    if not page.locator("input:visible, textarea:visible").count():
        opener = page.get_by_role("button", name=re.compile(r"^apply", re.I)).or_(
            page.get_by_role("link", name=re.compile(r"^apply|application$", re.I))).first
        if opener.count() and opener.is_visible():
            opener.click()
            _wait_for_form(page)
    body = page.inner_text("body")
    if page.locator("input[type=password]:visible").count():
        raise Blocked("login", "This site needs you to log in or create an account.")
    if not page.locator("input[type=email], input[type=file], input[name*=name i]").count():
        if CLOSED.search(body) or "error=true" in page.url:
            raise Blocked("closed", "The employer closed this posting.")
        if challenge(page):
            raise Blocked("captcha", "The site shows a CAPTCHA before the form.")
        raise Blocked("site", "No application form was found on the page.")
    return page


def _wait_for_form(page):
    from playwright.sync_api import TimeoutError as Late
    try:
        page.wait_for_selector("input[type=email], input[type=file], input[type=password]", state="attached", timeout=8_000)
        page.wait_for_load_state("networkidle", timeout=5_000)
    except Late:
        pass


def challenge(page):
    return page.evaluate(CHALLENGE)


def scan(page):
    """Every question on the form. Keys come from the label, so they survive a reload."""
    fields, used = [], {}
    for f in page.evaluate(SCAN):
        base = re.sub(r"[^a-z0-9]+", "_", f["label"].lower()).strip("_")[:70] or "field"
        used[base] = used.get(base, 0) + 1
        f["key"] = base if used[base] == 1 else f"{base}_{used[base]}"
        if f["kind"] == "combobox":
            f["options"] = _combo_options(page, f)
        fields.append(f)
    return fields


def public(fields):
    return [{k: f[k] for k in ("key", "label", "kind", "required", "options")} for f in fields]


def _at(page, ref):
    return page.locator(f'[data-ja="{ref}"]')


def _combo_options(page, f):
    """Read the choices of a short dropdown. Long or search-as-you-type lists return []."""
    from playwright.sync_api import Error
    try:
        _at(page, f["ref"]).click()
        page.wait_for_timeout(250)
        opts = [o.strip() for o in page.locator("[role=option]:visible").all_inner_texts()]
        page.keyboard.press("Escape")
        return opts if 0 < len(opts) <= 40 else []
    except Error:
        return []


def fill(page, fields, answers, files, letter):
    """Fill every answered field, then read each one back. Returns the list of fields that did not take."""
    from playwright.sync_api import Error
    failed = []
    # Files first: some sites read the resume and overwrite typed fields.
    for f in sorted(fields, key=lambda f: f["kind"] != "file"):
        a = answers.get(f["key"])
        if not a:
            continue
        value = {"resume": files["resume"], "letter": files["letter"], "letter-text": letter}.get(a["value"], a["value"]) \
            if isinstance(a["value"], str) else a["value"]
        try:
            if not _fill_one(page, f, value):
                failed.append(f["label"])
        except Error as e:
            failed.append(f"{f['label']} ({str(e).splitlines()[0][:80]})")
        if f["kind"] == "file":
            page.wait_for_timeout(600)
    return failed


def _fill_one(page, f, value):
    kind = f["kind"]
    if kind in ("text", "textarea"):
        el = _at(page, f["ref"])
        el.fill(value)
        got = el.input_value()
        if f.get("type") == "tel":  # sites reformat phone numbers
            return re.sub(r"\D", "", got)[-7:] == re.sub(r"\D", "", value)[-7:]
        return re.sub(r"\s+", " ", got).strip() == re.sub(r"\s+", " ", value).strip()
    if kind == "file":
        el = _at(page, f["ref"])
        el.set_input_files(value)
        name = value.rsplit("/", 1)[-1]
        page.wait_for_timeout(300)
        # Some sites swap the input for a chip with the file name.
        return name in page.inner_text("body") or bool(el.count() and el.evaluate("e => e.files.length"))
    if kind == "select":
        el = _at(page, f["ref"])
        el.select_option(label=value)
        return el.evaluate("e => e.options[e.selectedIndex].text.replace(/\\s+/g, ' ').trim()") == value
    if kind == "checkbox":
        el = _at(page, f["ref"])
        el.set_checked(bool(value), force=True)
        return el.is_checked() == bool(value)
    if kind == "checkboxes":
        els = [_at(page, f["refs"][f["options"].index(v)]) for v in value]
        for el in els:
            el.check(force=True)
        return all(el.is_checked() for el in els)
    if kind == "radio":
        el = _at(page, f["refs"][f["options"].index(value)])
        el.check(force=True)
        return el.is_checked()
    if kind == "buttons":
        el = _at(page, f["refs"][f["options"].index(value)])
        el.click()
        page.wait_for_timeout(150)
        return el.evaluate("""e => e.getAttribute('aria-pressed') === 'true' || e.getAttribute('aria-checked') === 'true'
            || /active|selected|checked/i.test(e.className) || [...e.parentElement.querySelectorAll('button')].some(b => b !== e && b.className !== e.className)""")
    if kind == "combobox":
        el = _at(page, f["ref"])
        el.click()
        if not f["options"]:
            el.fill("")
            el.press_sequentially(value, delay=25)
        # Search-as-you-type lists may need a moment.
        end = time.time() + 5
        while time.time() < end:
            opts = page.locator("[role=option]:visible")
            texts = [t.strip() for t in opts.all_inner_texts()]
            low = value.lower()
            i = next((i for i, t in enumerate(texts) if t.lower() == low), None)
            if i is None:
                close = [i for i, t in enumerate(texts) if t.lower().startswith(low)]
                i = close[0] if close and (len(close) == 1 or not f["options"]) else None
            if i is not None:
                chosen = texts[i]
                opts.nth(i).click()
                page.wait_for_timeout(200)
                box = el.locator("xpath=ancestor::*[self::div][position()<=6]").first
                around = el.evaluate("e => { let p = e; for (let i = 0; i < 6 && p.parentElement; i++) p = p.parentElement; return p.innerText; }")
                return chosen in around or el.input_value() == chosen or (box.count() and chosen in box.inner_text())
            page.wait_for_timeout(250)
        page.keyboard.press("Escape")
        return False
    return False



def submit_button(page):
    for loc in (page.get_by_role("button", name=re.compile(r"^\s*submit( your)?( my)?( application)?\s*$", re.I)),
                page.locator("#submit_app, #btn-submit, .ashby-application-form-submit-button, input[type=submit][value*=submit i]"),
                page.get_by_role("button", name=re.compile(r"^\s*(send|complete) application\s*$|^\s*apply\s*$", re.I))):
        for i in range(loc.count()):
            if loc.nth(i).is_visible() and loc.nth(i).is_enabled():
                return loc.nth(i)
    raise Blocked("site", "No Submit button was found.")


def press_submit(page, before_click):
    """Click Submit exactly once. Returns (outcome, text): confirmed, captcha, invalid or unclear."""
    from playwright.sync_api import Error
    button = submit_button(page)
    before = page.inner_text("body")
    if CONFIRMED.search(before):  # wording already on the page proves nothing later
        raise Blocked("site", "The page shows confirmation wording before submitting, so a result could not be trusted.")
    before_click()
    try:
        button.click(no_wait_after=True)
    except Error as e:
        return "unclear", f"The click reported an error: {str(e).splitlines()[0]}"
    end = time.time() + 25
    while time.time() < end:
        try:
            page.wait_for_timeout(500)
            text = page.inner_text("body")
            if m := CONFIRMED.search(text):
                start = max(0, m.start() - 80)
                return "confirmed", re.sub(r"\s+", " ", text[start:m.end() + 160]).strip()
            if ALREADY.search(text) and not ALREADY.search(before):
                return "unclear", "The site says you already applied for this job."
            if challenge(page):
                return "captcha", "A CAPTCHA appeared after Submit was pressed."
            if INVALID.search(text) and not INVALID.search(before):
                return "invalid", "The site rejected the form: " + INVALID.search(text)[0]
        except Error:
            continue  # page is navigating
    return "unclear", "The site showed no clear confirmation."
