(function () {
  const cache = {};
  let currentLang = "en";

  async function loadDict(lang) {
    if (!lang) return null;
    if (cache[lang]) return cache[lang];
    try {
      const res = await fetch(`/ble_area_detection/translations/${encodeURIComponent(lang)}.json`);
      if (!res.ok) return null;
      cache[lang] = await res.json();
      return cache[lang];
    } catch {
      return null;
    }
  }

  function t(key, vars) {
    const dict = cache[currentLang] || cache.en || {};
    let text = dict[key] ?? (cache.en && cache.en[key]) ?? key;
    if (vars) {
      for (const [k, v] of Object.entries(vars)) {
        text = text.replaceAll(`{${k}}`, String(v));
      }
    }
    return text;
  }

  function applyTranslations(root = document) {
    document.documentElement.lang = currentLang;
    if (cache[currentLang]?.page_title || cache.en?.page_title) {
      document.title = t("page_title");
    }
    for (const el of root.querySelectorAll("[data-i18n]")) {
      const val = t(el.dataset.i18n);
      if (val !== el.dataset.i18n) el.textContent = val;
    }
    for (const el of root.querySelectorAll("[data-i18n-html]")) {
      const val = t(el.dataset.i18nHtml);
      if (val !== el.dataset.i18nHtml) el.innerHTML = val;
    }
    for (const el of root.querySelectorAll("[data-i18n-placeholder]")) {
      const val = t(el.dataset.i18nPlaceholder);
      if (val !== el.dataset.i18nPlaceholder) el.placeholder = val;
    }
    for (const el of root.querySelectorAll("[data-i18n-title]")) {
      const val = t(el.dataset.i18nTitle);
      if (val !== el.dataset.i18nTitle) el.title = val;
    }
  }

  async function setLanguage(lang) {
    await loadDict("en");
    const norm = String(lang || "en").trim().toLowerCase().replace("_", "-");
    const base = norm.split("-")[0];
    if (norm !== "en" && (await loadDict(norm))) {
      currentLang = norm;
    } else if (base !== "en" && (await loadDict(base))) {
      currentLang = base;
    } else {
      currentLang = "en";
    }
    applyTranslations();
    return currentLang;
  }

  window.BLE_TRANSLATIONS = { t, setLanguage, applyTranslations, getLanguage: () => currentLang };
})();
