/* @CanalQb - Exclusive Design License 2026
 * No rodape das paginas de compliance, os links para outras paginas do site (exceto canalqb.com.br)
 * abrem em modal em vez de navegar. */
(function () {
  "use strict";
  var titles = { sobre: "Sobre", privacidade: "Política de Privacidade", cookies: "Política de Cookies", termos: "Termos de Uso", contato: "Contato" };
  function closeModal() {
    var m = document.getElementById("cqb-page-modal-bg");
    if (m) m.remove();
    document.removeEventListener("keydown", onKey);
  }
  function onKey(e) { if (e.key === "Escape") closeModal(); }
  function show(name) {
    fetch(name + ".html", { cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.text();
    }).then(function (html) {
      var doc = new DOMParser().parseFromString(html, "text/html");
      var art = doc.querySelector("article") || doc.body;
      var foot = art.querySelector("footer");
      if (foot) foot.remove();
      var bg = document.createElement("div");
      bg.id = "cqb-page-modal-bg";
      bg.setAttribute("role", "dialog");
      bg.setAttribute("aria-modal", "true");
      bg.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:2000;display:flex;align-items:flex-start;justify-content:center;padding:30px 12px;overflow:auto";
      var box = document.createElement("div");
      box.style.cssText = "background:#fff;border-radius:12px;max-width:900px;width:100%;padding:22px 26px;box-shadow:0 10px 40px rgba(0,0,0,.25);line-height:1.65;color:#333";
      box.innerHTML = '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;gap:10px"><strong style="color:#1f8a37;font-size:16px">' + titles[name] + '</strong><button type="button" id="cqb-page-modal-close" style="border:1px solid #ddd;background:#fff;border-radius:8px;padding:5px 10px;cursor:pointer;font-weight:600">Fechar</button></div><div>' + art.innerHTML + '</div>';
      bg.appendChild(box);
      document.body.appendChild(bg);
      bg.addEventListener("click", function (e) { if (e.target === bg) closeModal(); });
      box.querySelector("#cqb-page-modal-close").addEventListener("click", closeModal);
      document.addEventListener("keydown", onKey);
    }).catch(function () { window.location.href = name + ".html"; });
  }
  document.addEventListener("click", function (e) {
    var a = e.target && e.target.closest ? e.target.closest("footer.foot a[href$='.html']") : null;
    if (!a) return;
    var href = a.getAttribute("href") || "";
    var name = href.replace(/\.html$/, "");
    if (!titles[name]) return;
    e.preventDefault();
    show(name);
  });
})();
