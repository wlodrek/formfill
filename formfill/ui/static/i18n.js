/* FormFill UI translations: tiny, dependency-free.
 *
 *   <button data-i18n="fill.button">        textContent
 *   <textarea data-i18n-placeholder="…">    placeholder   (also data-i18n-title, data-i18n-aria)
 *   I18N.t("summary.filled", {n: 3, total: 10})       "{n}" placeholders; arrays are joined with ", "
 *   I18N.t("summary.found", {n: 5})                    plural objects {one, few, many, other} via Intl.PluralRules
 *   I18N.msg({code, params, text})                     server messages: "msg.<code>", else the English text
 *
 * Dictionaries live in i18n/<lang>.json (relative: the app may live under any path). The interface starts in Polish
 * unless a saved or browser language says otherwise; English fills any key a dictionary lacks.
 */
window.I18N = (() => {
  const SUPPORTED = ["pl", "en", "uk", "be", "de", "ru"];  // the order of the language menu
  const DEFAULT = "pl";  // no saved choice and no supported browser language: Polish
  const KEY = "formfill.lang";
  let lang = DEFAULT, dict = {}, fallback = {};
  const listeners = [];

  const store = {
    get() { try { return localStorage.getItem(KEY); } catch { return null; } },
    set(v) { try { localStorage.setItem(KEY, v); } catch { /* private mode */ } },
  };

  function detect() {
    const saved = store.get();
    if (SUPPORTED.includes(saved)) return saved;
    for (const l of navigator.languages || [navigator.language || ""]) {
      const code = String(l).slice(0, 2).toLowerCase();
      if (SUPPORTED.includes(code)) return code;
    }
    return DEFAULT;
  }

  async function load(code) {
    const r = await fetch(`i18n/${code}.json`, { cache: "no-cache" });
    if (!r.ok) throw new Error(`no dictionary for ${code}`);
    return r.json();
  }

  function t(key, params = {}) {
    let s = key in dict ? dict[key] : fallback[key];
    if (s == null) return null;
    if (typeof s === "object") s = s[new Intl.PluralRules(lang).select(Number(params.n) || 0)] ?? s.other;
    return String(s).replace(/\{(\w+)\}/g, (m, k) => {
      const v = params[k];
      return v == null ? m : Array.isArray(v) ? v.join(", ") : String(v);
    });
  }

  function msg(m) {
    if (m == null) return "";
    if (typeof m === "string") return m;
    const params = { ...(m.params || {}) };
    if (params.reason_code) params.reason = t("msg." + params.reason_code, params) ?? params.reason;
    return (m.code && t("msg." + m.code, params)) || m.text || "";
  }

  function apply(root = document) {
    const attrs = [["i18n", null], ["i18nPlaceholder", "placeholder"], ["i18nTitle", "title"], ["i18nAria", "aria-label"]];
    for (const [data, attr] of attrs) {
      const sel = "[data-" + data.replace(/[A-Z]/g, c => "-" + c.toLowerCase()) + "]";
      root.querySelectorAll(sel).forEach(el => {
        const s = t(el.dataset[data]);
        if (s == null) return;
        if (attr) el.setAttribute(attr, s); else el.textContent = s;
      });
    }
  }

  async function setLang(code) {
    if (!SUPPORTED.includes(code)) code = DEFAULT;
    try { dict = code === "en" ? fallback : await load(code); } catch { dict = fallback; code = "en"; }
    lang = code;
    document.documentElement.lang = code;
    store.set(code);
    apply();
    listeners.forEach(fn => fn(code));
  }

  async function init() {
    try { fallback = await load("en"); } catch { fallback = {}; }
    await setLang(detect());
  }

  return { SUPPORTED, t, msg, apply, setLang, init, onChange: fn => listeners.push(fn), get lang() { return lang; } };
})();
