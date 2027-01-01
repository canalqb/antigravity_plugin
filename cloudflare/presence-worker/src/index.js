// Contagem anônima de instâncias ativas e favoritos globais (estrelas) do Antigravity CanalQb.
// POST /heartbeat { id: "<hex aleatório>" } registra presença (sem e-mail, nome, IP ou token).
// GET / retorna o total agregado ativo nos últimos 3 minutos.
// GET /stars[?kind=provider|model|mcp|skill][&client_id=<hex>] retorna contagens globais de estrelas.
// POST /stars/toggle { kind, item_id, client_id, starred } registra/remove voto anônimo por cliente.
const ACTIVE_WINDOW_SECONDS = 180;
const PRUNE_AFTER_SECONDS = 86400;
const ALLOWED_STAR_KINDS = new Set(["provider", "model", "mcp", "skill"]);

let starsSchemaReady = false;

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

function normalizeItemId(raw) {
  const text = String(raw || "").trim().toLowerCase();
  if (!text || text.length > 160) return "";
  if (/[\x00-\x1f\x7f]/.test(text)) return "";
  return text;
}

function normalizeClientId(raw) {
  const text = String(raw || "").trim().toLowerCase();
  return /^[a-f0-9]{16,64}$/.test(text) ? text : "";
}

async function ensureStarsSchema(db) {
  if (starsSchemaReady) return;
  await db.batch([
    db.prepare(
      "CREATE TABLE IF NOT EXISTS stars (" +
      "kind TEXT NOT NULL, item_id TEXT NOT NULL, client_id TEXT NOT NULL, created_at INTEGER NOT NULL, " +
      "PRIMARY KEY (kind, item_id, client_id))"
    ),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_stars_kind_item ON stars(kind, item_id)"),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_stars_client ON stars(client_id)"),
  ]);
  starsSchemaReady = true;
}

export default {
  async fetch(request, env, ctx) {
    if (request.method === "OPTIONS") {
      return jsonResponse({}, 204);
    }
    const url = new URL(request.url);
    const now = Math.floor(Date.now() / 1000);

    // ---- Global Stars: GET /stars
    if ((request.method === "GET" || request.method === "HEAD") && url.pathname === "/stars") {
      await ensureStarsSchema(env.DB);
      const kindParam = String(url.searchParams.get("kind") || "").trim().toLowerCase();
      const filterKind = ALLOWED_STAR_KINDS.has(kindParam) ? kindParam : "";
      const clientId = normalizeClientId(url.searchParams.get("client_id"));

      const rowsRes = filterKind
        ? await env.DB.prepare(
            "SELECT kind, item_id, COUNT(*) AS cnt FROM stars WHERE kind=? GROUP BY kind, item_id"
          ).bind(filterKind).all()
        : await env.DB.prepare(
            "SELECT kind, item_id, COUNT(*) AS cnt FROM stars GROUP BY kind, item_id"
          ).all();

      const counts = {};
      for (const r of (rowsRes && rowsRes.results) || []) {
        counts[r.kind + ":" + r.item_id] = Math.max(0, Number(r.cnt || 0));
      }

      const mine = [];
      if (clientId) {
        const mineRes = filterKind
          ? await env.DB.prepare(
              "SELECT kind, item_id FROM stars WHERE client_id=? AND kind=?"
            ).bind(clientId, filterKind).all()
          : await env.DB.prepare(
              "SELECT kind, item_id FROM stars WHERE client_id=?"
            ).bind(clientId).all();
        for (const r of (mineRes && mineRes.results) || []) {
          mine.push(r.kind + ":" + r.item_id);
        }
      }

      return jsonResponse({
        counts,
        mine,
        updated_at: new Date(now * 1000).toISOString(),
      }, 200);
    }

    // ---- Global Stars: POST /stars/toggle
    if (request.method === "POST" && url.pathname === "/stars/toggle") {
      await ensureStarsSchema(env.DB);
      let body = null;
      try {
        body = await request.json();
      } catch (e) {
        return jsonResponse({ error: "invalid_json" }, 400);
      }
      const kind = String((body && body.kind) || "").trim().toLowerCase();
      const itemId = normalizeItemId(body && body.item_id);
      const clientId = normalizeClientId(body && body.client_id);
      if (!ALLOWED_STAR_KINDS.has(kind)) {
        return jsonResponse({ error: "invalid_kind" }, 400);
      }
      if (!itemId) {
        return jsonResponse({ error: "invalid_item_id" }, 400);
      }
      if (!clientId) {
        return jsonResponse({ error: "invalid_client_id" }, 400);
      }
      const starred = !!(body && body.starred);
      if (starred) {
        await env.DB.prepare(
          "INSERT INTO stars(kind, item_id, client_id, created_at) VALUES(?, ?, ?, ?) " +
          "ON CONFLICT(kind, item_id, client_id) DO UPDATE SET created_at=excluded.created_at"
        ).bind(kind, itemId, clientId, now).run();
      } else {
        await env.DB.prepare(
          "DELETE FROM stars WHERE kind=? AND item_id=? AND client_id=?"
        ).bind(kind, itemId, clientId).run();
      }
      const row = await env.DB.prepare(
        "SELECT COUNT(*) AS cnt FROM stars WHERE kind=? AND item_id=?"
      ).bind(kind, itemId).first();
      const count = Math.max(0, Number((row && row.cnt) || 0));
      return jsonResponse({
        ok: true,
        kind,
        item_id: itemId,
        starred,
        count,
      }, 200);
    }

    // ---- Presence: POST /heartbeat
    if (request.method === "POST" && (url.pathname === "/" || url.pathname === "/heartbeat")) {
      let body = null;
      try {
        body = await request.json();
      } catch (e) {
        return jsonResponse({ error: "invalid_json" }, 400);
      }
      const id = normalizeClientId(body && body.id);
      if (!id) {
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

    // ---- Presence: GET /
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
