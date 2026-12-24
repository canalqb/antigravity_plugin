// Contagem anônima de instâncias ativas do Antigravity CanalQb.
// POST /heartbeat { id: "<hex aleatório>" } registra presença (sem e-mail, nome, IP ou token).
// GET / retorna apenas o total agregado ativo nos últimos 3 minutos.
const ACTIVE_WINDOW_SECONDS = 180;
const PRUNE_AFTER_SECONDS = 86400;

function jsonResponse(body, status, extraHeaders) {
  return new Response(JSON.stringify(body), {
    status: status || 200,
    headers: Object.assign({
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store, no-cache, must-revalidate",
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type",
    }, extraHeaders || {}),
  });
}

export default {
  async fetch(request, env, ctx) {
    if (request.method === "OPTIONS") {
      return jsonResponse({}, 204);
    }
    const url = new URL(request.url);
    const now = Math.floor(Date.now() / 1000);

    if (request.method === "POST" && (url.pathname === "/" || url.pathname === "/heartbeat")) {
      let body = null;
      try {
        body = await request.json();
      } catch (e) {
        return jsonResponse({ error: "invalid_json" }, 400);
      }
      const id = String((body && body.id) || "").trim().toLowerCase();
      if (!/^[a-f0-9]{16,64}$/.test(id)) {
        return jsonResponse({ error: "invalid_id" }, 400);
      }
      await env.DB.prepare(
        "INSERT INTO presence(id, last_seen) VALUES(?, ?) " +
        "ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen"
      ).bind(id, now).run();
      if (ctx && ctx.waitUntil) {
        ctx.waitUntil(
          env.DB.prepare("DELETE FROM presence WHERE last_seen < ?")
            .bind(now - PRUNE_AFTER_SECONDS).run().catch(() => {})
        );
      }
      return jsonResponse({ ok: true, window_seconds: ACTIVE_WINDOW_SECONDS }, 200);
    }

    if (request.method === "GET" || request.method === "HEAD") {
      const cutoff = now - ACTIVE_WINDOW_SECONDS;
      const row = await env.DB.prepare(
        "SELECT COUNT(*) AS active FROM presence WHERE last_seen >= ?"
      ).bind(cutoff).first();
      const active = Math.max(0, Number((row && row.active) || 0));
      return jsonResponse({
        active,
        window_seconds: ACTIVE_WINDOW_SECONDS,
        updated_at: new Date(now * 1000).toISOString(),
      }, 200);
    }

    return jsonResponse({ error: "method_not_allowed" }, 405);
  },
};
