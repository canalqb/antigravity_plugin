/* Antigravity plugin canalqb - Google Integration Manager (site publico)
 * Le window.CQB_GOOGLE_CONFIG (gerado por scripts/build_site.py a partir de google_public.json,
 * somente dados publicos, sem credenciais privadas).
 * Implementa: Consent Mode V2 + banner de cookies, GTM, Google Tag/GA4, AdSense,
 * Search Console (meta de verificacao), Maps JS, reCAPTCHA e helpers de eventos/conversoes.
 * Evita carregar scripts duplicados (guarda window.__CQB_GOOGLE_LOADED).
 */
(function () {
  "use strict";
  var cfg = window.CQB_GOOGLE_CONFIG || {};
  var loaded = (window.__CQB_GOOGLE_LOADED = window.__CQB_GOOGLE_LOADED || {});
  function hasService(name) { return !!(cfg[name] && Object.keys(cfg[name]).length); }
  function loadScript(src, id, extra) {
    if (id && loaded[id]) return;
    if (id) loaded[id] = true;
    var s = document.createElement("script");
    s.async = true;
    s.src = src;
    if (id) s.id = id;
    if (extra) { if (extra.crossOrigin) s.crossOrigin = extra.crossOrigin; if (extra.referrerPolicy) s.referrerPolicy = extra.referrerPolicy; if (extra.onload) s.onload = extra.onload; if (extra.onerror) s.onerror = extra.onerror; }
    document.head.appendChild(s);
  }
  if (!hasService("adsense") && !hasService("ga4") && !hasService("google_tag") && !hasService("gtm") &&
      !hasService("consent_mode") && !hasService("search_console") && !hasService("google_ads") &&
      !hasService("maps") && !hasService("recaptcha")) { return; }

  // ---------- Consent Mode V2 ----------
  var consentCfg = cfg.consent_mode || {};
  var consentKey = "cqb_google_consent_v1";
  var stored = null;
  try { stored = JSON.parse(localStorage.getItem(consentKey) || "null"); } catch (e) { stored = null; }
  var defaults = {
    ad_storage: consentCfg.CONSENT_DEFAULT_AD_STORAGE || "denied",
    analytics_storage: consentCfg.CONSENT_DEFAULT_ANALYTICS_STORAGE || "denied",
    ad_user_data: consentCfg.CONSENT_DEFAULT_AD_USER_DATA || "denied",
    ad_personalization: consentCfg.CONSENT_DEFAULT_AD_PERSONALIZATION || "denied"
  };
  window.dataLayer = window.dataLayer || [];
  function gtag() { window.dataLayer.push(arguments); }
  window.gtag = window.gtag || gtag;
  gtag("consent", "default", {
    ad_storage: defaults.ad_storage, analytics_storage: defaults.analytics_storage,
    ad_user_data: defaults.ad_user_data, ad_personalization: defaults.ad_personalization,
    wait_for_update: 500
  });
  if (stored) gtag("consent", "update", stored);

  // ---------- GTM ----------
  var gtmId = cfg.gtm && cfg.gtm.GTM_CONTAINER_ID;
  if (gtmId && !loaded.gtm && !/^GTM-X+$/i.test(gtmId)) {
    loaded.gtm = true;
    (function (w, d, s, l, i) {
      w[l] = w[l] || []; w[l].push({ "gtm.start": new Date().getTime(), event: "gtm.js" });
      var f = d.getElementsByTagName(s)[0], j = d.createElement(s), dl = l !== "dataLayer" ? "&l=" + l : "";
      j.async = true; j.src = "https://www.googletagmanager.com/gtm.js?id=" + encodeURIComponent(i) + dl;
      f.parentNode.insertBefore(j, f);
    })(window, document, "script", "dataLayer", gtmId);
  }

  // ---------- Google Tag / GA4 ----------
  var ga4 = cfg.ga4 || {};
  var tagId = (cfg.google_tag && cfg.google_tag.GOOGLE_TAG_ID) || ga4.GA4_MEASUREMENT_ID || "";
  if (tagId && !/^(G|GT)-X+$/i.test(tagId) && !loaded.gtag) {
    loaded.gtag = true;
    loadScript("https://www.googletagmanager.com/gtag/js?id=" + encodeURIComponent(tagId), "cqb-gtag");
    gtag("js", new Date());
    gtag("config", tagId, { send_page_view: true });
    if (String(ga4.GA4_TRACK_CLICKS || "1") !== "0") {
      document.addEventListener("click", function (ev) {
        var a = ev.target && ev.target.closest ? ev.target.closest("a,button") : null;
        if (!a) return;
        gtag("event", "click", { link_text: (a.textContent || "").trim().slice(0, 80), link_url: a.href || "" });
      }, true);
    }
    if (String(ga4.GA4_TRACK_FORMS || "1") !== "0") {
      document.addEventListener("submit", function (ev) {
        var f = ev.target;
        gtag("event", "form_submit", { form_id: (f && f.id) || "form" });
      }, true);
    }
  }
  // Google Ads
  var adsCfg = cfg.google_ads || {};
  if (adsCfg.GOOGLE_ADS_CONVERSION_ID && !loaded.gads) {
    loaded.gads = true;
    loadScript("https://www.googletagmanager.com/gtag/js?id=" + encodeURIComponent(adsCfg.GOOGLE_ADS_CONVERSION_ID), "cqb-gads");
    gtag("config", adsCfg.GOOGLE_ADS_CONVERSION_ID);
  }

  // ---------- AdSense ----------
  var adsense = cfg.adsense || {};
  var pubId = adsense.ADSENSE_PUBLISHER_ID || "";
  if (pubId && String(adsense.ADSENSE_SCRIPT_ENABLED || "1") !== "0" && !loaded.adsense && !/^ca-pub-0+$/.test(pubId)) {
    loaded.adsense = true;
    loadScript("https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=" + encodeURIComponent(pubId), "cqb-adsense", { crossOrigin: "anonymous" });
  }
  // Espaços de anúncio: laterais (esquerdo/direito) e horizontal antes do rodapé
  function renderAdSlots() {
    if (!pubId || /^ca-pub-0+$/.test(pubId)) return;
    document.body.classList.add("cqb-ads-enabled");
    var blocks = adsense.ADSENSE_AD_BLOCKS || [];
    if (typeof blocks === "string") { try { blocks = JSON.parse(blocks); } catch (e) { blocks = []; } }
    if (!Array.isArray(blocks)) blocks = [];
    document.querySelectorAll(".cqb-ad[data-ad-position]").forEach(function (el) {
      var pos = el.getAttribute("data-ad-position");
      var block = null;
      for (var i = 0; i < blocks.length; i++) {
        var b = blocks[i] || {};
        if ((b.position || "") === pos || (b.id || "").indexOf(pos) >= 0) { block = b; break; }
      }
      var slot = block && block.slot ? String(block.slot).trim() : "";
      if (!slot || !/^\d+$/.test(slot)) {
        el.innerHTML = '<span class="ad-label">Publicidade</span>';
        el.title = "Espaço reservado para anúncio AdSense (slot pendente de aprovação/criação no AdSense)";
        return;
      }
      el.innerHTML = "";
      var ins = document.createElement("ins");
      ins.className = "adsbygoogle";
      ins.style.display = "block";
      ins.setAttribute("data-ad-client", pubId);
      ins.setAttribute("data-ad-slot", slot);
      ins.setAttribute("data-ad-format", (block && block.format) || "auto");
      ins.setAttribute("data-full-width-responsive", "true");
      if (pos === "left" || pos === "right") { ins.style.minHeight = "600px"; ins.style.width = "160px"; }
      else { ins.style.minHeight = "90px"; ins.style.width = "100%"; }
      el.appendChild(ins);
      try { (window.adsbygoogle = window.adsbygoogle || []).push({}); } catch (e) { }
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", renderAdSlots);
  else renderAdSlots();

  // ---------- Search Console (meta de verificacao) ----------
  var sc = cfg.search_console || {};
  if (sc.GOOGLE_SEARCH_CONSOLE_VERIFICATION && !document.querySelector('meta[name="google-site-verification"]')) {
    var meta = document.createElement("meta");
    meta.name = "google-site-verification";
    meta.content = sc.GOOGLE_SEARCH_CONSOLE_VERIFICATION;
    document.head.appendChild(meta);
  }

  // ---------- Maps ----------
  var maps = cfg.maps || {};
  if (maps.GOOGLE_MAPS_API_KEY && String(maps.MAPS_ENABLE_JS || "1") !== "0" && !loaded.maps) {
    loadScript("https://maps.googleapis.com/maps/api/js?key=" + encodeURIComponent(maps.GOOGLE_MAPS_API_KEY), "cqb-maps");
  }

  // ---------- reCAPTCHA ----------
  var rc = cfg.recaptcha || {};
  if (rc.GOOGLE_RECAPTCHA_SITE_KEY && !loaded.recaptcha) {
    loadScript("https://www.google.com/recaptcha/api.js?render=" + encodeURIComponent(rc.GOOGLE_RECAPTCHA_SITE_KEY), "cqb-recaptcha");
  }

  // ---------- Banner de consentimento ----------
  var bannerShown = false;
  function saveConsent(obj) {
    stored = obj;
    try { localStorage.setItem(consentKey, JSON.stringify(obj)); } catch (e) { }
    gtag("consent", "update", obj);
    var b = document.getElementById("cqb-consent-banner");
    if (b) b.remove();
    bannerShown = false;
  }
  function showBanner() {
    if (stored || bannerShown || !hasService("consent_mode")) return;
    bannerShown = true;
    var title = consentCfg.CONSENT_BANNER_TITLE || "Preferencias de cookies";
    var text = consentCfg.CONSENT_BANNER_TEXT || "Usamos cookies para analytics e publicidade. Voce pode aceitar todos, recusar os opcionais ou personalizar suas preferencias.";
    var wrap = document.createElement("div");
    wrap.id = "cqb-consent-banner";
    wrap.setAttribute("role", "dialog");
    wrap.setAttribute("aria-label", title);
    wrap.style.cssText = "position:fixed;left:0;right:0;bottom:0;z-index:1200;background:#fff;border-top:3px solid #28a745;box-shadow:0 -4px 18px rgba(0,0,0,.15);padding:14px 18px;font-family:'Segoe UI',Roboto,Arial,sans-serif;font-size:13px;color:#333";
    wrap.innerHTML =
      '<div style="max-width:1000px;margin:0 auto">' +
      '<strong style="color:#1f8a37">' + title.replace(/</g, "&lt;") + "</strong>" +
      '<p style="margin:6px 0 10px;line-height:1.5">' + text.replace(/</g, "&lt;") + "</p>" +
      '<div id="cqb-consent-custom" style="display:none;margin-bottom:10px">' +
      '<label><input type="checkbox" data-c="ad_storage"> armazenamento de anuncios (ad_storage)</label><br>' +
      '<label><input type="checkbox" data-c="analytics_storage"> armazenamento de analytics (analytics_storage)</label><br>' +
      '<label><input type="checkbox" data-c="ad_user_data"> dados do usuario para anuncios (ad_user_data)</label><br>' +
      '<label><input type="checkbox" data-c="ad_personalization"> personalizacao de anuncios (ad_personalization)</label>' +
      "</div>" +
      '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
      '<button type="button" data-act="all" style="background:#28a745;color:#fff;border:none;padding:8px 14px;border-radius:8px;cursor:pointer;font-weight:600">Aceitar todos</button>' +
      '<button type="button" data-act="reject" style="background:#fff;color:#333;border:1px solid #ccc;padding:8px 14px;border-radius:8px;cursor:pointer;font-weight:600">Recusar opcionais</button>' +
      '<button type="button" data-act="custom" style="background:#fff;color:#333;border:1px solid #ccc;padding:8px 14px;border-radius:8px;cursor:pointer;font-weight:600">Personalizar</button>' +
      "</div></div>";
    document.body.appendChild(wrap);
    wrap.addEventListener("click", function (ev) {
      var btn = ev.target.closest ? ev.target.closest("button[data-act]") : null;
      if (!btn) return;
      var act = btn.getAttribute("data-act");
      if (act === "all") {
        saveConsent({ ad_storage: "granted", analytics_storage: "granted", ad_user_data: "granted", ad_personalization: "granted" });
      } else if (act === "reject") {
        saveConsent({ ad_storage: "denied", analytics_storage: "denied", ad_user_data: "denied", ad_personalization: "denied" });
      } else if (act === "custom") {
        var box = document.getElementById("cqb-consent-custom");
        if (box.style.display === "none") {
          box.style.display = "block";
          btn.textContent = "Salvar preferencias";
          btn.setAttribute("data-act", "save");
        }
      } else if (act === "save") {
        var obj = {};
        wrap.querySelectorAll("#cqb-consent-custom input[data-c]").forEach(function (cb) {
          obj[cb.getAttribute("data-c")] = cb.checked ? "granted" : "denied";
        });
        saveConsent(obj);
      }
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", showBanner);
  else showBanner();

  // ---------- API publica de eventos ----------
  window.cqbTrack = function (name, params) { gtag("event", name, params || {}); };
  window.cqbTrackConversion = function (label, params) {
    if (!cfg.google_ads || !cfg.google_ads.GOOGLE_ADS_CONVERSION_ID) return;
    var sendTo = cfg.google_ads.GOOGLE_ADS_CONVERSION_ID + "/" + (label || cfg.google_ads.GOOGLE_ADS_CONVERSION_LABEL || "");
    gtag("event", "conversion", Object.assign({ send_to: sendTo }, params || {}));
  };
})();
