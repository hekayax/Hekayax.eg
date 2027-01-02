// V4.78 (بند ١٨): نسخة الوركر من مكان واحد — كل نص بيوصل للمستخدم بيتحسب منها.
const WORKER_VERSION = "5.29";

// V5.28 (بند ٥١٣): كل مفاتيح الحالة في الـDO كانت بلا `expirationTtl` ⇒ نمو بلا حد.
// ساعة للعدادات الساعية، ويوم للتكرار، وأسبوع للحدود العامة.
const STATE_TTL_SEC = { hourly: 60 * 60, dedupe: 24 * 60 * 60, counter: 7 * 24 * 60 * 60 };
const RATE_LIMIT_BUCKETS = {
  publish: [],  // النشر والرفض والـ Kill Switch — عداد مستقل لا يتأثر أبداً بفحص /status
  general: [],  // التوليد وفحص الحالة والربط
};
const RECENT_PUB_LOCKS = new Map();

// V5.28 (بند ٣٨٢): فحص صلاحيات توكن الوركر — تحذير مش فشل. GitHub بيرجّع `x-oauth-scopes`
// للتوكنات الكلاسيكية بس؛ التوكنات الدقيقة (Fine-Grained) مابترجّعش السطر ده، فبنقول
// "unknown_fine_grained" بدل ما ندّعي إننا عارفين الصلاحيات.
let _TOKEN_PERMS_CACHE = { key: "", at: 0, value: null };
async function probeTokenPermissions(env) {
  const now = Date.now();
  const token = (env.GITHUB_TOKEN || "").trim();
  const repo = getRepoSlug(env);
  const cacheKey = `${token}|${repo}`;
  if (_TOKEN_PERMS_CACHE.value && _TOKEN_PERMS_CACHE.key === cacheKey
      && now - _TOKEN_PERMS_CACHE.at < 600000) {
    return _TOKEN_PERMS_CACHE.value;
  }
  let value;
  if (!token || !repo) {
    value = { checked: false, reason: "token_or_repo_missing", warning: "GITHUB_TOKEN أو الريبو مش مضبوط" };
  } else {
    try {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 4000);
      const res = await fetch(`https://api.github.com/repos/${repo}`, {
        headers: { Authorization: `Bearer ${token}`, Accept: "application/vnd.github+json",
                   "User-Agent": "hekayax-worker" },
        signal: ctrl.signal,
      });
      clearTimeout(timer);
      const scopes = (res.headers.get("x-oauth-scopes") || "").trim();
      const accepted = (res.headers.get("x-accepted-github-permissions") || "").trim();
      if (!res.ok) {
        value = { checked: false, status: res.status, reason: "probe_failed",
                  warning: "تعذر قراءة صلاحيات التوكن (الرد مش 200)" };
      } else if (scopes) {
        const list = scopes.split(",").map((x) => x.trim()).filter(Boolean);
        const broad = list.filter((x) => ["admin:org", "delete_repo", "admin:repo_hook"].includes(x));
        value = { checked: true, kind: "classic", scopes: list,
                  warning: broad.length ? `صلاحيات واسعة: ${broad.join(", ")}` : "" };
      } else {
        value = { checked: true, kind: "fine_grained_or_unknown", accepted_permissions: accepted,
                  warning: "توكن دقيق أو بلا scopes معلنة — راجع الصلاحيات من GitHub يدوياً" };
      }
    } catch (e) {
      value = { checked: false, reason: "probe_error", warning: String(e && e.name || e) };
    }
  }
  _TOKEN_PERMS_CACHE = { key: cacheKey, at: now, value };
  return value;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === "GET" && (url.pathname === "/ping" || url.pathname === "/health")) {
      // V4.63 (بند ٧): RATE_LIMIT_KV اتشال — الـRateLimiterDO هو الحماية الوحيدة المربوطة.
      const hasDO = Boolean(env.RATE_LIMITER_DO);
      const rateLimitMode = hasDO ? "atomic_do" : "in_memory_only";
      const rateLimitWarning = hasDO
        ? ""
        : "RATE_LIMITER_DO غير مربوط — الحماية ناقصة عبر العزلات المتعددة (انشر عبر wrangler.toml لربط RateLimiterDO).";
      return new Response(
        JSON.stringify({
          ok: true,
          service: "hekayax-editorial-worker",
          version: WORKER_VERSION,
          authorized_configured: Boolean((env.ALLOWED_CHAT_ID || "").trim()),
          webhook_secret_configured: Boolean((env.TELEGRAM_WEBHOOK_SECRET || "").trim()),
          github_configured: Boolean(getRepoSlug(env) && (env.GITHUB_TOKEN || "").trim()),
          deadman_switch_configured: Boolean(getRepoSlug(env) && (env.GITHUB_TOKEN || "").trim()),
          deadman_switch_cron: "0 * * * *",
          do_rate_limit_configured: hasDO,
          rate_limit_mode: rateLimitMode,
          rate_limit_atomic: hasDO,
          rate_limit_warning: rateLimitWarning,
          idempotency_do_configured: Boolean(env.IDEMPOTENCY),
          idem_token_configured: Boolean(getExpectedIdemToken(env)),
          // V5.28 (بند ٣٨٢): صلاحيات توكن الوركر — معلومة تحذيرية، مش شرط لنجاح الفحص.
          token_permissions: await probeTokenPermissions(env),
          ts: Date.now(),
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }

    if (url.pathname.startsWith("/idem/")) {
      return handleIdempotencyRoute(request, env, url.pathname);
    }

    if (url.pathname === "/tg/recent") {
      return handleTgRecentRoute(request, env);
    }

    if (request.method !== "POST") {
      return new Response(`HekayaX | حكاية X Studio Worker V${WORKER_VERSION} Active`, { status: 200 });
    }

    const expectedSecret = (env.TELEGRAM_WEBHOOK_SECRET || "").trim();
    if (!expectedSecret) {
      console.error("SECURITY: TELEGRAM_WEBHOOK_SECRET is not set — rejecting POST webhook.");
      return new Response("Webhook secret not configured", { status: 503 });
    }
    const providedSecret = (request.headers.get("X-Telegram-Bot-Api-Secret-Token") || "").trim();
    if (!timingSafeEqual(providedSecret, expectedSecret)) {
      console.warn("SECURITY: Invalid X-Telegram-Bot-Api-Secret-Token header rejected.");
      return new Response("Forbidden", { status: 403 });
    }

    try {
      const update = await request.json();
      const chPost = update.channel_post || update.edited_channel_post;
      if (chPost && typeof chPost === "object") {
        await recordChannelPostLedger(chPost, env, Boolean(update.edited_channel_post));
      }
      if (update.message && update.message.text) {
        await handleMessage(update.message, env);
      } else if (update.callback_query) {
        await handleCallback(update.callback_query, env);
      }
    } catch (err) {
      console.error("Worker error:", err);
    }

    return new Response("OK", { status: 200 });
  },

  /**
   * V4.45: dead-man's switch — cron كل ساعة (`0 * * * *` من wrangler.toml).
   * بيبعت repository_dispatch لـGitHub للتحقق إن الجدولة شغالة (ولو جدولة GitHub اتأخرت أو اتوقفت،
   * الهارت-بيت الخارجي ده بيحرّك دورة فحص حقيقية بدل ما المنظومة تفضل ساكتة).
   * آمن تماماً: لو GITHUB_REPO أو GITHUB_TOKEN مش مضبوطين بيعمل skip من غير أي خطأ،
   * ومش بيبعت أكتر من مرة واحدة في الساعة (حجز ذرّي عبر RateLimiterDO لو مربوط + حجز في العزلة).
   */
  async scheduled(event, env, ctx) {
    const task = (async () => {
      try {
        const repo = getRepoSlug(env);
        const token = ((env && env.GITHUB_TOKEN) || "").trim();
        if (!repo || !token) {
          console.log("DEADMAN: skipped — GITHUB_REPO/GITHUB_TOKEN not configured (safe no-op).");
          return;
        }
        if (!(await deadmanHourlySlot(env))) {
          console.log("DEADMAN: skipped — hourly slot already dispatched.");
          return;
        }
        const cronLabel = (event && event.cron) || "0 * * * *";
        const res = await fetchWithTimeout(
          `https://api.github.com/repos/${repo}/dispatches`,
          {
            method: "POST",
            headers: {
              Authorization: `Bearer ${token}`,
              Accept: "application/vnd.github+json",
              "User-Agent": `HekayaX-Editorial-Worker-V${WORKER_VERSION}`,
              "Content-Type": "application/json",
            },
            body: JSON.stringify({
              event_type: "check_tokens",
              client_payload: {
                alert_only: "true",
                source: "worker_deadman_switch",
                fired_at: new Date().toISOString(),
                cron: cronLabel,
              },
            }),
          },
          10000
        );
        if (!res.ok) {
          console.error(`DEADMAN: hourly dispatch failed (HTTP ${res.status}) — GitHub schedule may be down.`);
          return;
        }
        console.log(`DEADMAN: hourly heartbeat dispatched to ${repo}.`);
      } catch (err) {
        console.error("DEADMAN: unexpected error (ignored, never breaks the Worker):", err);
      }
    })();
    if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(task);
    else await task;
  },
};

function timingSafeEqual(a, b) {
  if (!a || !b || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}

/**
 * Durable Object ذرّي حقيقي (Single-Threaded Atomic Rate Limiter) على مستوى شبكة Cloudflare بالكامل:
 * عند ربط env.RATE_LIMITER_DO في wrangler.toml، كل النداءات المتزامنة (حتى 100 ضغطة في نفس اللحظة)
 * تمر تسلسلياً وذرّياً عبر نفس المثيل فلا يحدث أي سباق (Zero Race Condition).
 */
export class RateLimiterDO {
  constructor(state) {
    this.state = state;
    this.windows = new Map();
  }

  async fetch(request, init) {
    const req = request instanceof Request ? request : new Request(request, init);
    const body = await req.json().catch(() => ({}));
    const reqUrl = new URL(req.url);
    if (reqUrl.pathname === "/deadman") {
      // V4.45: حجز ساعة واحدة للـdead-man's switch — ذرّي داخل الـDO (single-thread) وبيرجع allowed مرة واحدة لكل ساعة
      const hourKey = String(body.hour_key || "").trim() || String(Math.floor(Date.now() / 3600000));
      const storageKey = `deadman:${hourKey}`;
      const seen = await this.state.storage.get(storageKey);
      if (seen) {
        return new Response(JSON.stringify({ allowed: false, hour_key: hourKey }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      await this.state.storage.put(storageKey, Date.now(), { expirationTtl: STATE_TTL_SEC.hourly });
      return new Response(JSON.stringify({ allowed: true, hour_key: hourKey }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (reqUrl.pathname === "/dedupe") {
      // V4.72 (بند ٣): منع عاصفة dispatch — نفس (الأمر + الحزمة) خلال نافذة قصيرة بيترفض.
      // التنفيذ داخل الـDO ذرّي (single-thread)، فحتى الضغطات المتزامنة بتتسلسل صح.
      const dKey = String(body.key || "").trim();
      const winMs = Math.max(1000, parseInt(body.window_ms || "30000", 10));
      if (!dKey) {
        return new Response(JSON.stringify({ allowed: true, skipped: "no_key" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      const storageKey = `dedupe:${dKey}`;
      const nowMs = Date.now();
      const last = await this.state.storage.get(storageKey);
      const lastMs = typeof last === "number" ? last : 0;
      if (lastMs && nowMs - lastMs < winMs) {
        return new Response(JSON.stringify({ allowed: false, age_ms: nowMs - lastMs, window_ms: winMs }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      await this.state.storage.put(storageKey, nowMs, { expirationTtl: STATE_TTL_SEC.dedupe });
      return new Response(JSON.stringify({ allowed: true, age_ms: lastMs ? nowMs - lastMs : -1, window_ms: winMs }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    const bucket = String(body.bucket || "general");
    const limit = Math.max(1, parseInt(body.limit || "6", 10));
    const minuteWindow = Math.floor(Date.now() / 60000);
    const key = `${bucket}:${minuteWindow}`;

    // تنظيف النوافذ القديمة
    for (const k of this.windows.keys()) {
      if (!k.endsWith(`:${minuteWindow}`)) this.windows.delete(k);
    }

    let cur = this.windows.get(key);
    if (cur === undefined) {
      cur = (await this.state.storage.get(key)) || 0;
    }
    if (cur >= limit) {
      return new Response(JSON.stringify({ allowed: false, count: cur }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    const next = cur + 1;
    this.windows.set(key, next);
    await this.state.storage.put(key, next, { expirationTtl: STATE_TTL_SEC.counter });
    return new Response(JSON.stringify({ allowed: true, count: next }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }
}

const IDEM_STALE_SEC = 1800; // 30 دقيقة

function getExpectedIdemToken(env) {
  const fromEnv = env && typeof env.IDEM_TOKEN === "string" ? env.IDEM_TOKEN.trim() : "";
  if (fromEnv) return fromEnv;
  if (typeof process !== "undefined" && process && process.env && typeof process.env.IDEM_TOKEN === "string") {
    return process.env.IDEM_TOKEN.trim();
  }
  return "";
}

function jsonResp(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/**
 * Durable Object ذرّي متسق بقوة (Single-Threaded Strongly-Consistent Idempotency Anchor — V4.38):
 * يخزّن المفتاح `pkg:<pkg_id>` في storage الدائم مع تسلسل ذرّي كامل (promise queue + DO single-thread)
 * لمنع أي سباق نشر مكرر عبر runners متزامنة دون الحاجة إلى KV namespace.
 */
export class IdemDO {
  constructor(state) {
    this.state = state;
    this._serial = Promise.resolve();
  }

  _enqueue(fn) {
    const run = this._serial.then(fn, fn);
    this._serial = run.then(() => undefined, () => undefined);
    return run;
  }

  async fetch(request, init) {
    const req = request instanceof Request ? request : new Request(request, init);
    return this._enqueue(async () => {
      try {
      const url = new URL(req.url);
      const body = await req.json().catch(() => ({}));
      const pkgId = String(body.pkg_id || "").trim();
      if (!pkgId) {
        return jsonResp({ ok: false, error: "missing_pkg_id" }, 400);
      }
      const key = `pkg:${pkgId}`;
      const plat = String(body.platform || "").trim().toLowerCase();
      // V4.35 (بند 4): الـDO يستخدم ساعته هو فقط (Date.now()) لحساب العمر والقفل؛
      // وطابع العميل (body.ts) يُحفظ كـ client_ts للعرض فقط ولا يؤثر على مدة القفل أبداً!
      const nowSec = Math.floor(Date.now() / 1000);
      const clientTs = Number.isFinite(Number(body.ts)) && Number(body.ts) > 0
        ? Math.floor(Number(body.ts))
        : 0;

      if (url.pathname === "/claim") {
        const kind = String(body.kind || "").trim();
        const cur = (await this.state.storage.get(key)) || null;

        let slot = null;
        if (cur) {
          if (plat && cur.platforms && typeof cur.platforms === "object") {
            slot = cur.platforms[plat] || null;
          } else if (plat && cur.platform && String(cur.platform).toLowerCase() !== plat && !cur.platforms) {
            slot = null;
          } else {
            slot = cur;
          }
        }

        if (slot && slot.status === "published") {
          return jsonResp({
            claimed: false,
            status: "published",
            media_id: String(slot.media_id || ""),
            platform: String(slot.platform || plat || ""),
            ts: Number(slot.ts || 0),
          });
        }

        if (slot && slot.status === "uncertain") {
          return jsonResp({
            claimed: false,
            status: "uncertain",
            reason_code: String(slot.reason_code || "migrated_non_numeric_media_id"),
            platform: String(slot.platform || plat || ""),
            ts: Number(slot.ts || 0),
          });
        }

        let staleReclaimed = false;
        let priorTs = 0;
        if (slot && slot.status === "inflight") {
          const slotTs = Number(slot.ts || 0);
          const ageSec = nowSec - slotTs;
          if (ageSec < IDEM_STALE_SEC) {
            return jsonResp({
              claimed: false,
              status: "inflight",
              platform: String(slot.platform || plat || ""),
              ts: slotTs,
              age_sec: Math.max(0, ageSec),
            });
          }
          staleReclaimed = true;
          priorTs = slotTs;
        }

        const nextSlot = {
          status: "inflight",
          kind: kind || (slot && slot.kind) || "",
          platform: plat || (slot && slot.platform) || "",
          ts: nowSec,
          ...(clientTs ? { client_ts: clientTs } : {}),
          ...(priorTs ? { prior_ts: priorTs } : {}),
        };
        const nextRec = cur && typeof cur === "object" ? { ...cur } : {};
        if (plat) {
          const plats = (nextRec.platforms && typeof nextRec.platforms === "object") ? { ...nextRec.platforms } : {};
          if (!nextRec.platforms && nextRec.platform && nextRec.status) {
            plats[String(nextRec.platform).toLowerCase()] = {
              status: nextRec.status,
              media_id: nextRec.media_id || "",
              platform: nextRec.platform,
              ts: nextRec.ts || 0,
            };
          }
          plats[plat] = nextSlot;
          nextRec.platforms = plats;
          nextRec.status = nextSlot.status;
          nextRec.kind = nextSlot.kind;
          nextRec.platform = plat;
          nextRec.ts = nowSec;
        } else {
          Object.assign(nextRec, nextSlot);
        }

        await this.state.storage.put(key, nextRec, { expirationTtl: STATE_TTL_SEC.counter });
        return jsonResp({
          claimed: true,
          stale_reclaimed: staleReclaimed,
          status: "inflight",
          platform: plat || "",
          ts: nowSec,
          ...(clientTs ? { client_ts: clientTs } : {}),
          ...(priorTs ? { prior_ts: priorTs } : {}),
        });
      }

      if (url.pathname === "/commit") {
        const mediaId = String(body.media_id || "").trim();
        const cur = (await this.state.storage.get(key)) || {};
        const pubSlot = {
          status: "published",
          media_id: mediaId,
          platform: plat || String(cur.platform || ""),
          ts: nowSec,
          ...(clientTs ? { client_ts: clientTs } : {}),
        };
        const nextRec = typeof cur === "object" && cur ? { ...cur } : {};
        const plats = (nextRec.platforms && typeof nextRec.platforms === "object") ? { ...nextRec.platforms } : {};
        if (plat) {
          plats[plat] = pubSlot;
          nextRec.platforms = plats;
        }
        nextRec.status = "published";
        nextRec.media_id = mediaId;
        nextRec.platform = pubSlot.platform;
        nextRec.ts = nowSec;
        await this.state.storage.put(key, nextRec, { expirationTtl: STATE_TTL_SEC.counter });
        return jsonResp({ ok: true, committed: true, ...pubSlot });
      }

      if (url.pathname === "/get") {
        const cur = (await this.state.storage.get(key)) || null;
        if (!cur) {
          return jsonResp({ found: false, status: "none", pkg_id: pkgId });
        }
        if (plat && cur.platforms && typeof cur.platforms === "object") {
          const pSlot = cur.platforms[plat] || null;
          if (!pSlot) {
            return jsonResp({ found: false, status: "none", pkg_id: pkgId, platform: plat, platforms: cur.platforms });
          }
          return jsonResp({ found: true, pkg_id: pkgId, ...pSlot, platforms: cur.platforms });
        }
        return jsonResp({ found: true, pkg_id: pkgId, ...cur });
      }

      if (url.pathname === "/clear") {
        const cur = (await this.state.storage.get(key)) || null;
        const expected = body.expected_slot;
        if (expected && typeof expected === "object") {
          // Compare and clear under the same DO serialization as claim/commit.
          const slot = plat && cur && cur.platforms ? cur.platforms[plat]
            : (cur && (!plat || !cur.platform || String(cur.platform).toLowerCase() === plat) ? cur : null);
          const status = String((slot && slot.status) || "none");
          const ts = Number((slot && slot.ts) || 0);
          if (status === "published" || status !== expected.status || ts !== Number(expected.ts || 0)) {
            return jsonResp({ ok: true, cleared: false, conflict: true, pkg_id: pkgId, platform: plat });
          }
          if (!slot) return jsonResp({ ok: true, cleared: false, pkg_id: pkgId, platform: plat });
        }
        if (!cur) {
          return jsonResp({ ok: true, cleared: false, pkg_id: pkgId });
        }
        if (plat && cur.platforms && typeof cur.platforms === "object") {
          const plats = { ...cur.platforms };
          const existed = Boolean(plats[plat]);
          delete plats[plat];
          if (Object.keys(plats).length === 0) {
            await this.state.storage.delete(key);
          } else {
            const nextRec = { ...cur, platforms: plats };
            if (String(nextRec.platform || "").toLowerCase() === plat) {
              const firstK = Object.keys(plats)[0];
              nextRec.status = plats[firstK].status;
              nextRec.media_id = plats[firstK].media_id || "";
              nextRec.platform = firstK;
              nextRec.ts = plats[firstK].ts || 0;
            }
            await this.state.storage.put(key, nextRec, { expirationTtl: STATE_TTL_SEC.counter });
          }
          return jsonResp({ ok: true, cleared: existed, pkg_id: pkgId, platform: plat });
        }
        await this.state.storage.delete(key);
        return jsonResp({ ok: true, cleared: true, pkg_id: pkgId });
      }

      if (url.pathname === "/migrate_non_numeric") {
        const cur = (await this.state.storage.get(key)) || null;
        if (!cur || typeof cur !== "object") {
          return jsonResp({ ok: true, migrated: false, pkg_id: pkgId });
        }
        const numericRe = /^[1-9][0-9]{0,29}(?:_[1-9][0-9]{0,29})?$/;
        const isInvalidMid = (m) => !numericRe.test(String(m || "").trim());
        let changed = false;
        const migratedPlatforms = [];
        const nextRec = { ...cur };

        if (nextRec.platforms && typeof nextRec.platforms === "object") {
          const plats = { ...nextRec.platforms };
          for (const [pName, pSlot] of Object.entries(plats)) {
            if (pSlot && typeof pSlot === "object" && pSlot.status === "published" && isInvalidMid(pSlot.media_id)) {
              const oldMid = String(pSlot.media_id || "");
              plats[pName] = {
                ...pSlot,
                status: "uncertain",
                media_id: "",
                migrated_from_media_id: oldMid,
                reason_code: "migrated_non_numeric_media_id",
                migrated_at: nowSec,
              };
              changed = true;
              migratedPlatforms.push({ pkg_id: pkgId, platform: pName, old_media_id: oldMid });
            }
          }
          nextRec.platforms = plats;
        }
        if (nextRec.status === "published" && isInvalidMid(nextRec.media_id)) {
          const oldTopMid = String(nextRec.media_id || "");
          nextRec.status = "uncertain";
          nextRec.media_id = "";
          nextRec.migrated_from_media_id = oldTopMid;
          nextRec.reason_code = "migrated_non_numeric_media_id";
          nextRec.migrated_at = nowSec;
          changed = true;
          if (migratedPlatforms.length === 0) {
            migratedPlatforms.push({ pkg_id: pkgId, platform: String(nextRec.platform || ""), old_media_id: oldTopMid });
          }
        }
        if (changed) {
          await this.state.storage.put(key, nextRec, { expirationTtl: STATE_TTL_SEC.counter });
        }
        return jsonResp({ ok: true, migrated: changed, pkg_id: pkgId, migrated_entries: migratedPlatforms });
      }

      if (url.pathname === "/index_add") {
        const idxMap = (await this.state.storage.get("all_pkg_ids")) || {};
        idxMap[pkgId] = nowSec;
        await this.state.storage.put("all_pkg_ids", idxMap, { expirationTtl: STATE_TTL_SEC.counter });
        return jsonResp({ ok: true, count: Object.keys(idxMap).length });
      }

      if (url.pathname === "/index_list") {
        const idxMap = (await this.state.storage.get("all_pkg_ids")) || {};
        const keySet = new Set(Object.keys(idxMap));
        if (this.state && this.state.storage && typeof this.state.storage.list === "function") {
          try {
            const listed = await this.state.storage.list({ prefix: "pkg:" });
            if (listed && typeof listed.keys === "function") {
              for (const k of listed.keys()) {
                const s = String(k || "");
                if (s.startsWith("pkg:") && s.length > 4) keySet.add(s.slice(4));
              }
            } else if (Array.isArray(listed)) {
              for (const k of listed) {
                const s = String(k || "");
                if (s.startsWith("pkg:") && s.length > 4) keySet.add(s.slice(4));
              }
            }
          } catch (_) {}
        }
        return jsonResp({ ok: true, pkg_ids: Array.from(keySet) });
      }

      if (url.pathname === "/tg_log") {
        const msgId = String(body.message_id || "").trim();
        if (!/^[1-9][0-9]{0,29}$/.test(msgId)) {
          return jsonResp({ ok: false, error: "invalid_message_id" }, 400);
        }
        const chatIdStr = String(body.chat_id ?? "").trim();
        const chatUserStr = String(body.chat_username || "").trim().replace(/^@+/, "").toLowerCase();
        const mgIdStr = String(body.media_group_id || "").trim();
        const normCap = normalizeCaptionForLedger(body.normalized_caption ?? body.caption ?? body.text ?? "");
        const kindStr = String(body.kind || "text").trim().toLowerCase();
        const msgDate = Number.isFinite(Number(body.date)) && Number(body.date) > 0
          ? Math.floor(Number(body.date))
          : nowSec;
        const isEdited = Boolean(body.edited);
        const mediaFileIds = Array.isArray(body.media_file_ids)
          ? body.media_file_ids.map((x) => String(x || "").trim()).filter(Boolean)
          : [];

        const list = (await this.state.storage.get("tg_channel_posts")) || [];
        const existingIdx = list.findIndex(
          (item) => item && String(item.message_id) === msgId && String(item.chat_id || "") === chatIdStr
        );
        if (existingIdx >= 0) {
          const prev = list[existingIdx];
          list[existingIdx] = {
            ...prev,
            chat_id: chatIdStr || prev.chat_id || "",
            chat_username: chatUserStr || prev.chat_username || "",
            media_group_id: mgIdStr || prev.media_group_id || "",
            normalized_caption: (isEdited || normCap) ? normCap : (prev.normalized_caption || ""),
            kind: kindStr || prev.kind || "text",
            date: msgDate || prev.date || nowSec,
            ...(mediaFileIds.length > 0 ? { media_file_ids: mediaFileIds } : {}),
            updated_at: nowSec,
          };
        } else {
          list.push({
            message_id: msgId,
            chat_id: chatIdStr,
            chat_username: chatUserStr,
            media_group_id: mgIdStr,
            normalized_caption: normCap,
            kind: kindStr,
            date: msgDate,
            ...(mediaFileIds.length > 0 ? { media_file_ids: mediaFileIds } : {}),
            logged_at: nowSec,
          });
        }
        const trimmed = list.length > 1000 ? list.slice(list.length - 1000) : list;
        await this.state.storage.put("tg_channel_posts", trimmed, { expirationTtl: STATE_TTL_SEC.counter });
        return jsonResp({ ok: true, logged: true, message_id: msgId, count: trimmed.length });
      }

      if (url.pathname === "/tg_recent") {
        const list = (await this.state.storage.get("tg_channel_posts")) || [];
        const targetChat = String(body.chat_id || "").trim();
        const lim = Math.max(1, Math.min(100, parseInt(body.limit || "100", 10) || 100));
        let filtered = list;
        if (targetChat) {
          if (targetChat.startsWith("@")) {
            const targetUser = targetChat.slice(1).toLowerCase();
            filtered = list.filter(
              (item) =>
                item &&
                ((item.chat_username && String(item.chat_username).toLowerCase() === targetUser) ||
                  String(item.chat_id || "") === targetChat)
            );
          } else {
            filtered = list.filter((item) => item && String(item.chat_id || "") === targetChat);
          }
        }
        const recent = filtered.slice().reverse().slice(0, lim);
        let oldestTs = 0;
        for (const item of recent) {
          const d = Number(item && item.date ? item.date : 0);
          if (d > 0 && (oldestTs === 0 || d < oldestTs)) oldestTs = d;
        }
        return jsonResp({ ok: true, records: recent, count: recent.length, total_stored: filtered.length, oldest_ts: oldestTs });
      }

      return jsonResp({ ok: false, error: "not_found" }, 404);
      } catch (doErr) {
        return jsonResp({
          ok: false,
          error: "idem_do_internal_error",
          detail: String(doErr && doErr.message ? doErr.message : doErr).slice(0, 160),
        }, 500);
      }
    });
  }
}

async function handleIdempotencyRoute(request, env, pathname) {
  if (request.method !== "POST") {
    return jsonResp({ ok: false, error: "method_not_allowed" }, 405);
  }
  const expectedToken = getExpectedIdemToken(env);
  const providedToken = (request.headers.get("X-Idem-Token") || "").trim();
  if (!expectedToken || !timingSafeEqual(providedToken, expectedToken)) {
    return jsonResp({ ok: false, error: "unauthorized" }, 401);
  }

  const action = pathname.slice("/idem/".length);
  if (!["claim", "commit", "get", "clear", "audit", "migrate"].includes(action)) {
    return jsonResp({ ok: false, error: "not_found" }, 404);
  }

  const body = await request.json().catch(() => ({}));
  if (!body || typeof body !== "object") {
    return jsonResp({ ok: false, error: "invalid_json" }, 400);
  }

  // Primary strongly-consistent Durable Object store (IDEMPOTENCY -> IdemDO)
  const idemBinding = env && env.IDEMPOTENCY;
  if (!idemBinding || typeof idemBinding.idFromName !== "function") {
    return jsonResp({ ok: false, error: "idempotency_do_not_bound" }, 503);
  }

  if (action === "audit" || action === "migrate") {
    const idxStub = idemBinding.get(idemBinding.idFromName("global:index"));
    const idxResp = await idxStub.fetch("https://idem-do.internal/index_list", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pkg_id: "global:index" }),
    });
    const idxData = await idxResp.json().catch(() => ({}));
    if (!idxResp.ok || !Array.isArray(idxData.pkg_ids)) {
      return jsonResp({ ok: false, error: "idempotency_index_unavailable" }, 503);
    }
    const idSet = new Set(idxData.pkg_ids);
    if (Array.isArray(body.pkg_ids)) {
      for (const rawP of body.pkg_ids) {
        const cleanP = String(rawP || "").trim();
        if (cleanP) idSet.add(cleanP);
      }
    }
    const numericRe = /^[1-9][0-9]{0,29}(?:_[1-9][0-9]{0,29})?$/;
    const isInvalidMid = (m) => !numericRe.test(String(m || "").trim());
    const invalidEntries = [];
    const migratedEntries = [];

    for (const pid of idSet) {
      const pStub = idemBinding.get(idemBinding.idFromName(`pkg:${pid}`));
      if (action === "audit") {
        const gResp = await pStub.fetch("https://idem-do.internal/get", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pkg_id: pid }),
        });
        const rec = await gResp.json().catch(() => ({}));
        if (!rec || !rec.found) continue;
        if (rec.platforms && typeof rec.platforms === "object") {
          for (const [pName, pSlot] of Object.entries(rec.platforms)) {
            if (pSlot && pSlot.status === "published" && isInvalidMid(pSlot.media_id)) {
              invalidEntries.push({ pkg_id: pid, platform: pName, status: pSlot.status, media_id: String(pSlot.media_id || "") });
            }
          }
        } else if (rec.status === "published" && isInvalidMid(rec.media_id)) {
          invalidEntries.push({ pkg_id: pid, platform: String(rec.platform || ""), status: rec.status, media_id: String(rec.media_id || "") });
        }
      } else {
        const mResp = await pStub.fetch("https://idem-do.internal/migrate_non_numeric", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pkg_id: pid }),
        });
        const mData = await mResp.json().catch(() => ({}));
        if (Array.isArray(mData.migrated_entries)) {
          migratedEntries.push(...mData.migrated_entries);
        }
      }
    }

    if (action === "audit") {
      return jsonResp({ ok: true, total_scanned: idSet.size, invalid_count: invalidEntries.length, invalid_entries: invalidEntries });
    }
    return jsonResp({ ok: true, total_scanned: idSet.size, migrated_count: migratedEntries.length, migrated_entries: migratedEntries });
  }

  const pkgId = String(body.pkg_id || "").trim();
  if (!pkgId) {
    return jsonResp({ ok: false, error: "missing_pkg_id" }, 400);
  }

  if (action === "claim" || action === "commit") {
    const idxStub = idemBinding.get(idemBinding.idFromName("global:index"));
    await idxStub.fetch("https://idem-do.internal/index_add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pkg_id: pkgId }),
    }).catch(() => {});
  }

  const id = idemBinding.idFromName(`pkg:${pkgId}`);
  const stub = idemBinding.get(id);
  return stub.fetch(`https://idem-do.internal/${action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}



function normalizeCaptionForLedger(text) {
  if (!text) return "";
  return String(text)
    .normalize("NFKC")
    .replace(/[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\uFE0F]/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

function classifyChannelPostKind(cp) {
  if (!cp || typeof cp !== "object") return "text";
  if (cp.media_group_id) return "album";
  if (cp.video) return "video";
  if (cp.photo) return "photo";
  if (cp.audio || cp.voice || cp.document) return "media";
  return "text";
}

function extractChannelMediaIds(cp) {
  const ids = [];
  if (!cp || typeof cp !== "object") return ids;
  if (Array.isArray(cp.photo)) {
    for (const p of cp.photo) {
      if (p && typeof p === "object") {
        if (p.file_id) ids.push(String(p.file_id));
        if (p.file_unique_id) ids.push(String(p.file_unique_id));
      }
    }
  }
  if (cp.video && typeof cp.video === "object") {
    if (cp.video.file_id) ids.push(String(cp.video.file_id));
    if (cp.video.file_unique_id) ids.push(String(cp.video.file_unique_id));
  }
  if (cp.document && typeof cp.document === "object") {
    if (cp.document.file_id) ids.push(String(cp.document.file_id));
    if (cp.document.file_unique_id) ids.push(String(cp.document.file_unique_id));
  }
  return ids;
}

async function recordChannelPostLedger(cp, env, isEdited = false) {
  const idemBinding = env && env.IDEMPOTENCY;
  if (!idemBinding || typeof idemBinding.idFromName !== "function") {
    return false;
  }
  const msgId = String(cp.message_id || "").trim();
  if (!/^[1-9][0-9]{0,29}$/.test(msgId)) {
    return false;
  }
  const chatObj = cp.chat && typeof cp.chat === "object" ? cp.chat : {};
  const payload = {
    pkg_id: "tg:channel_ledger",
    message_id: msgId,
    chat_id: String(chatObj.id ?? "").trim(),
    chat_username: String(chatObj.username || "").trim().replace(/^@+/, "").toLowerCase(),
    media_group_id: String(cp.media_group_id || "").trim(),
    normalized_caption: normalizeCaptionForLedger(cp.caption || cp.text || ""),
    kind: classifyChannelPostKind(cp),
    date: Number.isFinite(Number(cp.date)) && Number(cp.date) > 0 ? Math.floor(Number(cp.date)) : Math.floor(Date.now() / 1000),
    media_file_ids: extractChannelMediaIds(cp),
    edited: Boolean(isEdited),
  };
  const stub = idemBinding.get(idemBinding.idFromName("tg:channel_ledger"));
  const resp = await stub.fetch("https://idem-do.internal/tg_log", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return Boolean(resp && resp.ok);
}

async function handleTgRecentRoute(request, env) {
  if (request.method !== "POST") {
    return jsonResp({ ok: false, error: "method_not_allowed" }, 405);
  }
  const expectedToken = getExpectedIdemToken(env);
  const providedToken = (request.headers.get("X-Idem-Token") || "").trim();
  if (!expectedToken || !timingSafeEqual(providedToken, expectedToken)) {
    return jsonResp({ ok: false, error: "unauthorized" }, 401);
  }
  const body = await request.json().catch(() => ({}));
  if (!body || typeof body !== "object") {
    return jsonResp({ ok: false, error: "invalid_json" }, 400);
  }
  const idemBinding = env && env.IDEMPOTENCY;
  if (!idemBinding || typeof idemBinding.idFromName !== "function") {
    return jsonResp({ ok: false, error: "idempotency_do_not_bound" }, 503);
  }
  const stub = idemBinding.get(idemBinding.idFromName("tg:channel_ledger"));
  return stub.fetch("https://idem-do.internal/tg_recent", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      pkg_id: "tg:channel_ledger",
      chat_id: String(body.chat_id || "").trim(),
      limit: body.limit || 100,
    }),
  });
}

/**
 * عدّاد Rate-Limit ذرّي على مستويين (إصلاح Section 4.3 / Item #9):
 * 1. حجز متزامن فوري (Synchronous Pre-Await) داخل العزلة قبل أي await:
 *    يمنع تماماً سباق 20 ضغطة متزامنة في نفس اللحظة (20 ضغطة متزامنة -> يُسمح بالحد فقط).
 * 2. إذا رُبط Durable Object (env.RATE_LIMITER_DO): تحقق ذرّي عالمي عبر كل العزلات؛
 *    وإلا يتحقق من KV/Edge Cache كطبقة ثانية بين العزلات.
 */
async function checkRateLimit(env, bucketName = "general", maxPerMinute = 6) {
  // 1. حجز ذرّي متزامن قبل أي await (يمنع سباق الطلبات المتزامنة في نفس العزلة 100%)
  const bucket = RATE_LIMIT_BUCKETS[bucketName] || RATE_LIMIT_BUCKETS.general;
  const now = Date.now();
  while (bucket.length > 0 && now - bucket[0] > 60000) {
    bucket.shift();
  }
  if (bucket.length >= maxPerMinute) {
    return false;
  }
  bucket.push(now);

  // 2. طبقة التزامن العالمية الذرّية عبر Durable Object إن كان مربوطاً
  if (env && env.RATE_LIMITER_DO && typeof env.RATE_LIMITER_DO.idFromName === "function") {
    try {
      const id = env.RATE_LIMITER_DO.idFromName(`global-${bucketName}`);
      const stub = env.RATE_LIMITER_DO.get(id);
      const r = await stub.fetch("https://rate-limiter.internal/check", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ bucket: bucketName, limit: maxPerMinute }),
      });
      if (r.ok) {
        const data = await r.json();
        return Boolean(data.allowed);
      }
    } catch (err) {
      console.warn("RATE_LIMITER_DO error, falling back:", err);
    }
  }

  // V4.63 (بند ٧): طبقة الـKV الاحتياطية اتشالت (كانت غير ذرّية ومش مربوطة في wrangler.toml أصلاً).
  return true;
}

function isDuplicatePublishClick(pubKey, cooldownMs = 15000) {
  const now = Date.now();
  for (const [k, ts] of RECENT_PUB_LOCKS.entries()) {
    if (now - ts > cooldownMs) RECENT_PUB_LOCKS.delete(k);
  }
  if (RECENT_PUB_LOCKS.has(pubKey)) return true;
  RECENT_PUB_LOCKS.set(pubKey, now);
  return false;
}

async function fetchWithTimeout(url, options = {}, timeoutMs = 10000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

/**
 * أمان مشدّد:
 * 1. يرفض أي جروب أو قناة — يسمح بالمحادثات الخاصة (chat.type === "private") فقط!
 * 2. يتطابق chat.id حرفياً مع ALLOWED_CHAT_ID (Fail-Closed).
 */
function isAuthorized(chat, env) {
  if (!chat || chat.type !== "private") {
    return false;
  }
  const allowedRaw = (env.ALLOWED_CHAT_ID || "").trim();
  if (!allowedRaw) {
    return false;
  }
  const allowedList = allowedRaw.split(",").map((s) => s.trim()).filter(Boolean);
  return allowedList.includes(String(chat.id));
}

// V4.78 (بند ١٥٦): مين ضغط الزرار — from.id وfrom.username مع كل callback في اللوج والـaudit.
let CURRENT_ACTOR = { id: "", username: "", name: "" };

function actorFromCallback(cb) {
  const from = (cb && cb.from) || {};
  return {
    id: from.id != null ? String(from.id) : "",
    username: String(from.username || ""),
    name: String([from.first_name, from.last_name].filter(Boolean).join(" ")),
  };
}

function withActor(payload) {
  const base = payload && typeof payload === "object" ? payload : {};
  if (!CURRENT_ACTOR.id) return base;
  return {
    ...base,
    actor_id: CURRENT_ACTOR.id,
    actor_username: CURRENT_ACTOR.username,
    actor_name: CURRENT_ACTOR.name,
  };
}

const DEADMAN_HOUR_KEYS = new Set();

async function deadmanHourlySlot(env) {
  // حجز الساعة الحالية: في العزلة نفسها (Set) + عبر RateLimiterDO لو مربوط (يمنع التكرار بين العزلات)
  const hourKey = new Date().toISOString().slice(0, 13);
  if (DEADMAN_HOUR_KEYS.has(hourKey)) return false;
  DEADMAN_HOUR_KEYS.add(hourKey);
  if (DEADMAN_HOUR_KEYS.size > 4) {
    for (const k of Array.from(DEADMAN_HOUR_KEYS)) {
      if (k !== hourKey) DEADMAN_HOUR_KEYS.delete(k);
    }
  }
  if (env && env.RATE_LIMITER_DO && typeof env.RATE_LIMITER_DO.idFromName === "function") {
    try {
      const id = env.RATE_LIMITER_DO.idFromName("deadman-hourly");
      const stub = env.RATE_LIMITER_DO.get(id);
      const r = await stub.fetch("https://rate-limiter.internal/deadman", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ hour_key: hourKey }),
      });
      if (r.ok) {
        const data = await r.json();
        return Boolean(data.allowed);
      }
    } catch (err) {
      console.warn("DEADMAN: DO guard error, in-memory guard only:", err);
    }
  }
  return true;
}

function getRepoSlug(env) {
  const repo = (env.GITHUB_REPO || env.REPO_NAME || "").trim();
  if (repo.includes("/")) return repo;
  const owner = (env.GITHUB_OWNER || "").trim();
  return owner && repo ? `${owner}/${repo}` : repo;
}

async function tgApi(env, method, payload) {
  const res = await fetchWithTimeout(
    `https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`,
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) },
    10000
  );
  return res.json();
}

const DISPATCH_DEDUPE_WINDOW_MS = 30000; // V4.72 (بند ٣): نفس الأمر لنفس الحزمة في آخر ٣٠ ثانية = تكرار
const DISPATCH_DEDUPE_SEEN = new Map();

function dispatchDedupeKey(eventType, clientPayload) {
  const payload = clientPayload && typeof clientPayload === "object" ? clientPayload : {};
  const pkgId = String(payload.pkg_id || "").trim();
  if (pkgId) return `${eventType}:${pkgId}`;
  // أوامر بلا حزمة (توليد/خطة): المفتاح = الأمر + الموضوع + الصيغة، عشان ضغطتين متتاليتين متكررتين تترفض
  const topic = String(payload.topic || "").trim();
  const fmt = String(payload.content_format || payload.format || "").trim();
  return topic || fmt ? `${eventType}:${topic}:${fmt}` : eventType;
}

async function isDuplicateDispatch(env, key) {
  const nowMs = Date.now();
  // 1. حجز متزامن داخل العزلة قبل أي await
  const lastMem = DISPATCH_DEDUPE_SEEN.get(key) || 0;
  if (lastMem && nowMs - lastMem < DISPATCH_DEDUPE_WINDOW_MS) {
    return { dup: true, age_ms: nowMs - lastMem };
  }
  DISPATCH_DEDUPE_SEEN.set(key, nowMs);
  if (DISPATCH_DEDUPE_SEEN.size > 200) {
    for (const [k, ts] of Array.from(DISPATCH_DEDUPE_SEEN)) {
      if (nowMs - ts > DISPATCH_DEDUPE_WINDOW_MS * 4) DISPATCH_DEDUPE_SEEN.delete(k);
    }
  }
  // 2. طبقة عالمية ذرّية عبر Durable Object إن كان مربوطاً — بتمنع التكرار بين العُزَل المختلفة
  if (env && env.RATE_LIMITER_DO && typeof env.RATE_LIMITER_DO.idFromName === "function") {
    try {
      const id = env.RATE_LIMITER_DO.idFromName("dispatch-dedupe");
      const stub = env.RATE_LIMITER_DO.get(id);
      const r = await stub.fetch("https://rate-limiter.internal/dedupe", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key, window_ms: DISPATCH_DEDUPE_WINDOW_MS }),
      });
      if (r.ok) {
        const data = await r.json();
        return { dup: !data.allowed, age_ms: data.age_ms };
      }
    } catch (err) {
      console.warn("DISPATCH dedupe DO error, falling back to in-memory:", err);
    }
  }
  return { dup: false, age_ms: -1 };
}

async function dispatchGithub(env, eventType, clientPayload) {
  const isCriticalOp = ["publish_package", "reject_package", "toggle_pause"].includes(eventType);
  const bucket = isCriticalOp ? "publish" : "general";
  const limit = isCriticalOp ? 10 : 6;
  if (!(await checkRateLimit(env, bucket, limit))) {
    return { ok: false, status: 429, detail: `تجاوزت الحد المؤقت (${limit} أوامر/دقيقة في فئة ${bucket}) — انتظر لحظات ثم أعد المحاولة.` };
  }
  // V4.72 (بند ٣): نفس الأمر لنفس الحزمة في آخر ٣٠ ثانية مابيتنفذش تاني (كان بيعمل ٢٠+ تشغيلة في ٣ دقايق).
  const dedupeKey = dispatchDedupeKey(eventType, clientPayload);
  const dupInfo = await isDuplicateDispatch(env, dedupeKey);
  if (dupInfo.dup) {
    console.log(`DISPATCH: duplicate suppressed (${dedupeKey}, age=${dupInfo.age_ms}ms)`);
    return {
      ok: false,
      status: 429,
      duplicate: true,
      detail: "الأمر ده اتبعت لنفس الحزمة خلال آخر ٣٠ ثانية — اتلغى التكرار تلقائياً. استنى شوية قبل أي محاولة تانية.",
    };
  }
  const repo = getRepoSlug(env);
  // V4.64 (بند ٣): توكن احتياطي GH_PAT_BACKUP — لو الأساسي رجّع 401/403 بنجرّب الاحتياطي مرة واحدة.
  const primaryToken = ((env && env.GITHUB_TOKEN) || "").trim();
  const backupToken = ((env && env.GH_PAT_BACKUP) || "").trim();
  if (!repo || (!primaryToken && !backupToken)) {
    return { ok: false, status: 500, detail: "GITHUB_REPO أو GITHUB_TOKEN/GH_PAT_BACKUP غير مضبوط في Cloudflare" };
  }
  const tokens = [primaryToken, backupToken].filter(Boolean);
  for (let ti = 0; ti < tokens.length; ti++) {
  const token = tokens[ti];
  const res = await fetchWithTimeout(
    `https://api.github.com/repos/${repo}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "User-Agent": `HekayaX-Editorial-Worker-V${WORKER_VERSION}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ event_type: eventType, client_payload: withActor(clientPayload) }),
    },
    10000
  );
  if (res.ok) return { ok: true, status: res.status, token_used: ti === 0 ? "primary" : "backup" };
  const errTxt = await res.text().catch(() => "");
  if ((res.status === 401 || res.status === 403) && ti < tokens.length - 1) {
    console.log(`DISPATCH: primary token rejected (HTTP ${res.status}) — retrying with GH_PAT_BACKUP`);
    continue;
  }
  return { ok: false, status: res.status, detail: errTxt.slice(0, 200) };
  }
  return { ok: false, status: 500, detail: "DISPATCH: no usable token" };
}

function formatLabel(fmt) {
  const map = {
    reel: "🎬 ريلز عميق + حكاية تُسمع MP3",
    carousel: "📚 ألبوم كاروسيل (6 شرائح)",
    card: "🖼️ بطاقة حكمة (مربع آمن للسكرين شوت)",
    story_photo: "📖 حكاية في صورة (كابشن طويل)",
    text_post: "✍️ بوست نصي تفاعلي (فيسبوك)",
    comment_card: "💬 بطاقة من تعليق متابع",
    response_episode: "🗣️ حلقة استجابة (رد ريلز على تعليق)",
    episode_zero: "🏛️ الحلقة رقم صفر (التعريفية المثبّتة)",
  };
  return map[fmt] || "🎬 منشور جديد";
}

async function sendMainPanel(chatId, env) {
  await tgApi(env, "sendMessage", {
    chat_id: chatId,
    text:
      `🏛️ منصة HekayaX | حكاية X (V${WORKER_VERSION})\n\n` +
      "• صفر موسيقى | لوجو logo.png | راوٍ ثابت | خطوط متحقّق منها\n" +
      "• حفظ النص الكامل (>1000 حرف) + استرجاع رقم الحلقة عند الرفض/إعادة الصياغة\n" +
      "• جدولة مقاومة للتأخير والتوقيت الصيفي + تأمين خاص فقط\n\n" +
      "اختر من الأزرار، أو أرسل فكرة ببادئة:\n" +
      "ريلز: / كاروسيل: / بطاقة: / حكاية: / بوست: / تعليق: الاسم | النص / رد: الاسم | التعليق",
    reply_markup: {
      inline_keyboard: [
        [{ text: "🎬 ريلز جديد (معاينة + MP3)", callback_data: "gen:reel:false" }],
        [
          { text: "📚 كاروسيل (6 شرائح)", callback_data: "gen:carousel:false" },
          { text: "🖼️ بطاقة حكمة", callback_data: "gen:card:false" },
        ],
        [
          { text: "📖 حكاية في صورة", callback_data: "gen:story_photo:false" },
          { text: "✍️ بوست نصي (فيسبوك)", callback_data: "gen:text_post:false" },
        ],
        [
          { text: "🏛️ الحلقة صفر (التعريفية)", callback_data: "gen:episode_zero:false" },
          { text: "📊 تقرير حصاد الشهر", callback_data: "menu:harvest" },
        ],
        [
          { text: "🧪 اختبار كامل (دقيقة)", callback_data: "menu:smoke" },
          { text: "🧪 Dry-Run (ريلز)", callback_data: "gen:reel:true" },
        ],
        [
          { text: "📈 تقرير الجمعة", callback_data: "menu:evolve" },
          { text: "🔍 فحص الربط", callback_data: "menu:check" },
        ],
        [
          { text: "🛑 إيقاف النشر (Kill Switch)", callback_data: "ctrl:pause" },
          { text: "▶️ استئناف التشغيل", callback_data: "ctrl:resume" },
        ],
        [
          { text: "📊 حالة التشغيل", callback_data: "menu:status" },
          { text: "📉 سحب التحليلات الآن", callback_data: "menu:analytics" },
        ],
      ],
    },
  });
}

async function handleMessage(msg, env) {
  const chat = msg.chat || {};
  const chatId = chat.id;
  const text = (msg.text || "").trim();
  if (!text) return;

  // أمر /myid يعمل دائماً في المحادثة الخاصة لمساعدة المالك في اكتشاف أي خطأ إملائي في ALLOWED_CHAT_ID
  if (text === "/myid" && chat.type === "private") {
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text: `🔐 Chat ID الخاص بك هو: ${chatId}\nتأكد من تطابقه مع ALLOWED_CHAT_ID في Cloudflare وTELEGRAM_CHAT_ID في GitHub.`,
    });
    return;
  }

  if (!isAuthorized(chat, env)) {
    if (chat.type === "private" && (text === "/start" || text === "/panel")) {
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: "⛔ غير مصرح لك باستخدام هذا البوت. (إن كنت المالك أرسل /myid وتأكد من ALLOWED_CHAT_ID).",
      });
    }
    return;
  }

  if (text === "/start" || text === "/panel") {
    await sendMainPanel(chatId, env);
    return;
  }
  if (text === "/status") {
    await sendStatus(chatId, env);
    return;
  }
  if (text === "/check") {
    await triggerSimpleEvent(chatId, "check_tokens", "🔍 جاري فحص ربط ميتا والصلاحيات والـ Worker...", env);
    return;
  }
  if (text === "/plan") {
    await triggerSimpleEvent(chatId, "plan_content", "🗺️ جاري إعداد خطة تجريبية للريل (الفكرة + المشاهد + تقدير الطلبات) قبل الرندر...", env);
    return;
  }
  if (text === "/preflight") {
    await triggerSimpleEvent(chatId, "preflight_check", "🔎 جاري فحص Preflight (المفاتيح + الخطوط + الذاكرة + ميزانية الميديا)...", env);
    return;
  }
  if (text === "/test" || text === "/smoke") {
    await triggerSimpleEvent(chatId, "smoke_test", "🧪 جاري تشغيل الاختبار الكامل (فحص الخطوط + اللوجو + بطاقة + 5ث صوت)...", env);
    return;
  }
  if (text === "/evolve") {
    await triggerSimpleEvent(chatId, "run_evolve", "📈 جاري سحب الإحصائيات وإعداد التقرير الأسبوعي...", env);
    return;
  }
  if (text === "/analytics") {
    await triggerSimpleEvent(chatId, "sync_analytics", "📉 جاري سحب تحليلات المنشورات والمتابعين وفحص تنبيه الانتشار (3×)...", env);
    return;
  }
  if (text === "/library") {
    // V4.78 (بند ١٠٢): /library — عدد العناصر والتوزيع على المحاور وآخر عنصر اتستخدم.
    // المكتبة نفسها في الريبو (memory/library/items.json)، والملخص بيتحدّث مع كل بناء.
    try {
      const summaryUrl = "https://raw.githubusercontent.com/" + (env.GITHUB_REPO || "heekaya/hekayax") + "/" + (env.GITHUB_BRANCH || "main") + "/memory/library/summary.json";
      const sr = await fetch(summaryUrl, { cf: { cacheTtl: 60 } });
      if (sr.ok) {
        const sj = await sr.json();
        const dist = Object.entries(sj.pillars || {}).map(([k, v]) => `• ${k}: ${v}`).join("\n");
        await tgApi(env, "sendMessage", {
          chat_id: chatId,
          text: `📚 المكتبة: ${sj.count} عنصر\n${dist}\n\nآخر عنصر اتستخدم: ${sj.last_id || "—"}\nالمستخدم: ${sj.used_count || 0} · المتبقي: ${sj.remaining || 0}`,
        });
      } else {
        await tgApi(env, "sendMessage", { chat_id: chatId, text: "⚠️ مقدرتش أقرا ملخص المكتبة الآن." });
      }
    } catch (e) {
      await tgApi(env, "sendMessage", { chat_id: chatId, text: "⚠️ خطأ في قراءة المكتبة: " + String(e).slice(0, 120) });
    }
    return;
  }
  if (text === "/pause") {
    await triggerPauseToggle(chatId, "pause", env);
    return;
  }
  if (text === "/pending") {
    // V4.78 (بند ٧١): /pending — يعيد إرسال معاينات لكل الحزم المستنية (بحد أقصى ٥ في الطلب).
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text: "📨 بجيب الحزم المستنية وبيبعت معايناتها من جديد...",
    });
    const resPending = await dispatchGithub(env, "pending_previews", { chat_id: String(chatId) });
    if (!resPending.ok) {
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: `⚠️ تعذر إرسال طلب الحزم المستنية (${resPending.status}): ${resPending.detail || ""}`,
      });
    }
    return;
  }
  if (text === "/resume") {
    await sendResumeConfirmation(chatId, env);
    return;
  }
  if (text.startsWith("/verify_pub ")) {
    const parts = text.trim().split(/\s+/);
    const pkgId = parts[1] || "";
    const platform = (parts[2] || "").toLowerCase();
    const mediaId = parts.slice(3).join(" ").trim();
    if (!pkgId || !["ig", "fb", "tg"].includes(platform) || !mediaId) {
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: "⚠️ الصيغة الصحيحة: /verify_pub <pkg_id> <ig|fb|tg> <POST_ID>",
      });
      return;
    }
    const res = await dispatchGithub(env, "resolve_uncertain", {
      chat_id: String(chatId),
      pkg_id: pkgId,
      platform,
      outcome: "published",
      media_id: mediaId,
    });
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text: res.ok
        ? `✅ جاري تسجيل تأكيد نشر ${platform.toUpperCase()} للحزمة #${pkgId} بالمعرّف (${mediaId})...`
        : `⚠️ تعذر إرسال التأكيد (${res.status}): ${res.detail || ""}`,
    });
    return;
  }

  // الرد (Reply) لتعديل الوصف/النص قبل النشر
  const replied = msg.reply_to_message;
  if (replied && replied.message_id) {
    const existingMarkup = replied.reply_markup;
    const isMediaPreview = Boolean(replied.video || (replied.photo && replied.photo.length > 0));
    const isPublishableText = Boolean(replied.text && existingMarkup && JSON.stringify(existingMarkup).includes("pub:"));

    if (isMediaPreview) {
      const editRes = await tgApi(env, "editMessageCaption", {
        chat_id: chatId,
        message_id: replied.message_id,
        caption: text.slice(0, 1000),
        reply_markup: existingMarkup,
      });
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: editRes?.ok ? "✅ تم تحديث الوصف بنجاح! اضغط زر النشر متى شئت." : "⚠️ تعذر تحديث الوصف (تأكد أنه أقل من 1000 حرف).",
      });
      return;
    }

    if (isPublishableText) {
      const editRes = await tgApi(env, "editMessageText", {
        chat_id: chatId,
        message_id: replied.message_id,
        text: text.slice(0, 3900),
        reply_markup: existingMarkup,
      });
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: editRes?.ok ? "✅ تم تحديث النص بنجاح! اضغط زر النشر متى شئت." : "⚠️ تعذر تحديث نص هذه الرسالة.",
      });
      return;
    }

    // V5.18 (بند ٣١٣): أي رد على رسالة معاينة (كاروسيل/ريل/بوست) = تعديل على نفس الحزمة.
    // قبل كده الرد على ألبوم الكاروسيل كان بيعدّي للمسار العام ويولّد **حزمة جديدة** كاملة.
    if (replied.media_group_id || replied.caption !== undefined) {
      const editRes = await tgApi(env, "editMessageCaption", {
        chat_id: chatId,
        message_id: replied.message_id,
        caption: text.slice(0, 1000),
        reply_markup: existingMarkup,
      });
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: editRes?.ok
          ? "✅ تم تحديث نص البطاقة على نفس الحزمة (مفيش حزمة جديدة)."
          : "⚠️ تعذر تعديل البطاقة — افتح الحزمة من زر «تعديل» أو ابعت الأمر بصيغة «كاروسيل: …» لو قصدك حزمة جديدة.",
      });
      return;
    }

    // رد على رسالة مش معاينة: ممنوع توليد حزمة جديدة بالغلط.
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text: "✋ الرسالة دي رد على رسالة تانية، فمش هتولّد حزمة جديدة. " +
            "لو عايز تعدّل: اعمل Reply على صورة/نص المعاينة نفسه. " +
            "ولو عايز حزمة جديدة اكتب الأمر صريح: «ريلز: …» أو «كاروسيل: …».",
    });
    return;
  }

  let fmt = "reel";
  let topic = text;
  const prefixMatch = text.match(/^(ريلز|كاروسيل|بطاقة|حكاية|بوست|تعليق|رد)\s*[:：-]\s*([\s\S]+)$/);
  if (prefixMatch) {
    const pMap = {
      ريلز: "reel",
      كاروسيل: "carousel",
      بطاقة: "card",
      حكاية: "story_photo",
      بوست: "text_post",
      تعليق: "comment_card",
      رد: "response_episode",
    };
    fmt = pMap[prefixMatch[1]] || "reel";
    topic = prefixMatch[2].trim();
  }

  await triggerGenerate(chatId, fmt, topic, false, env, { manual: true });
}

async function triggerGenerate(chatId, fmt, topic, dryRun, env, opts = {}) {
  // V4.78 (بند ١٣): «جاري تجهيز» بتتبعت **بس** لطلبه هو بنفسه (زر/أمر يدوي)، وبعد ما الإرسال
  // يعدّي فعلاً. التشغيلات المجدولة/التلقائية مابتعلنش بداية، والتكرار المكبوت (نفس الأمر في
  // آخر ٣٠ ثانية) مابيبعتش ولا رسالة بداية ولا رسالة خطأ — ده كان سبب الفيضان.
  const manual = opts && opts.manual === true;
  const eta = fmt === "reel" || fmt === "episode_zero" || fmt === "response_episode" ? "دقيقتين تقريباً" : "30 ثانية تقريباً";
  const dryNote = dryRun ? " [🧪 Dry-Run]" : "";
  const topicLine = topic ? `\n📌 الفكرة: «${topic.slice(0, 140)}»` : "";

  const res = await dispatchGithub(env, "generate_content", {
    chat_id: String(chatId),
    content_format: fmt,
    topic: String(topic || "").slice(0, 500),
    auto_publish: "false",
    dry_run: dryRun ? "true" : "false",
  });

  if (res.ok) {
    if (manual) {
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: `⏳ جاري تجهيز ${formatLabel(fmt)}${dryNote}${topicLine} — المعاينة هنا خلال ${eta}.`,
      });
    }
    return;
  }
  if (res.duplicate) {
    console.log(`TRIGGER: duplicate suppressed (${fmt}) — no start message, no error message`);
    return;
  }
  await tgApi(env, "sendMessage", { chat_id: chatId, text: `⚠️ تعذر تشغيل GitHub Actions (${res.status}): ${res.detail || ""}` });
}

async function triggerSimpleEvent(chatId, eventType, message, env) {
  if (message) {
    await tgApi(env, "sendMessage", { chat_id: chatId, text: message });
  }
  const res = await dispatchGithub(env, eventType, { chat_id: String(chatId) });
  if (!res.ok) {
    await tgApi(env, "sendMessage", { chat_id: chatId, text: `⚠️ تعذر إرسال الأمر إلى GitHub (${res.status}): ${res.detail || ""}` });
  }
}

async function sendResumeConfirmation(chatId, env) {
  // خطوة التأكيد الأولى للاستئناف (للزر ctrl:resume وللأمر النصي /resume) — لا تُرسل إلى GitHub حتى يؤكد المالك (V4.38)
  await tgApi(env, "sendMessage", {
    chat_id: chatId,
    text:
      "⚠️ تأكيد استئناف التشغيل:\n" +
      "سيتم فحص تطابق ساعة النظام مع توقيت الخادم أولاً؛ وعند التطابق تُزال أقفال التوقف ومرجع الساعة المتجمّد.\n" +
      "هل تريد المتابعة؟",
    reply_markup: {
      inline_keyboard: [
        [
          { text: "✅ تأكيد الاستئناف الآن", callback_data: "ctrl:resume_confirm" },
          { text: "↩️ إلغاء", callback_data: "ctrl:resume_cancel" },
        ],
      ],
    },
  });
}

async function triggerPauseToggle(chatId, action, env) {
  const msg = action === "pause" ? "🛑 جاري تفعيل الإيقاف الطارئ (Kill Switch)..." : "▶️ جاري استئناف تشغيل المنظومة...";
  await tgApi(env, "sendMessage", { chat_id: chatId, text: msg });
  const res = await dispatchGithub(env, "toggle_pause", { chat_id: String(chatId), action });
  if (!res.ok) {
    await tgApi(env, "sendMessage", { chat_id: chatId, text: `⚠️ تعذر تنفيذ أمر التحكم (${res.status}): ${res.detail || ""}` });
  }
}

async function handleCallback(cb, env) {
  const chat = (cb.message && cb.message.chat) || {};
  const chatId = chat.id;
  const messageId = cb.message ? cb.message.message_id : 0;
  CURRENT_ACTOR = actorFromCallback(cb);
  // السطر ده بيطبع دايماً — حتى لو الضغطة اترفضت — عشان نعرف مين حاول.
  console.log(
    `CALLBACK_ACTOR: from_id=${CURRENT_ACTOR.id || "-"} from_username=${CURRENT_ACTOR.username || "-"} ` +
    `from_name=${CURRENT_ACTOR.name || "-"} data=${String((cb && cb.data) || "").slice(0, 80)} ` +
    `chat_id=${chatId} authorized=${isAuthorized(chat, env)}`
  );
  if (!isAuthorized(chat, env)) {
    await tgApi(env, "answerCallbackQuery", { callback_query_id: cb.id });
    return;
  }

  const data = cb.data || "";
  await tgApi(env, "answerCallbackQuery", { callback_query_id: cb.id });
  if (data === "noop") return;

  if (data.startsWith("gen:")) {
    const parts = data.split(":");
    await triggerGenerate(chatId, parts[1] || "reel", "", parts[2] === "true", env, { manual: true });
    return;
  }
  if (data === "ctrl:resume") {
    await sendResumeConfirmation(chatId, env);
    return;
  }
  if (data === "ctrl:resume_confirm") {
    await tgApi(env, "editMessageReplyMarkup", {
      chat_id: chatId,
      message_id: messageId,
      reply_markup: { inline_keyboard: [[{ text: "⏳ جاري فحص الساعة واستئناف التشغيل...", callback_data: "noop" }]] },
    });
    await triggerPauseToggle(chatId, "resume", env);
    return;
  }
  if (data === "ctrl:resume_cancel") {
    await tgApi(env, "editMessageText", {
      chat_id: chatId,
      message_id: messageId,
      text: "↩️ تم إلغاء استئناف التشغيل.",
    });
    return;
  }
  if (data === "ctrl:pause") {
    await triggerPauseToggle(chatId, "pause", env);
    return;
  }
  if (data === "menu:smoke") {
    await triggerSimpleEvent(chatId, "smoke_test", "🧪 جاري تشغيل الاختبار الكامل (فحص الخطوط + اللوجو + بطاقة + 5ث صوت)...", env);
    return;
  }
  if (data === "menu:check") {
    await triggerSimpleEvent(chatId, "check_tokens", "🔍 جاري فحص الربط وصحة النظام...", env);
    return;
  }
  if (data === "menu:evolve") {
    await triggerSimpleEvent(chatId, "run_evolve", "📈 جاري سحب الإحصائيات الفعلية وتحديث خطة الأسبوع القادم...", env);
    return;
  }
  if (data === "menu:status") {
    await sendStatus(chatId, env);
    return;
  }
  if (data === "menu:harvest") {
    // V4.50 (بند 4): «حصاد الشهر» بقى تقرير تليجرام (main.maybe_send_monthly_harvest) مش منشور كاروسيل.
    await triggerSimpleEvent(chatId, "monthly_harvest", "📊 جاري تجهيز تقرير حصاد الشهر (رسالة تقرير، مش منشور)...", env);
    return;
  }
  if (data === "menu:analytics") {
    await triggerSimpleEvent(chatId, "sync_analytics", "📉 جاري سحب تحليلات المنشورات والمتابعين وفحص تنبيه الانتشار (3×)...", env);
    return;
  }
  if (data.startsWith("pstatus:")) {
    const pkgId = data.split(":")[1] || "";
    const res = await dispatchGithub(env, "package_status", { chat_id: String(chatId), pkg_id: pkgId });
    if (!res.ok) {
      await tgApi(env, "sendMessage", { chat_id: chatId, text: `⚠️ تعذر جلب حالة النشر للحزمة #${pkgId} (${res.status}): ${res.detail || ""}` });
    }
    return;
  }
  if (data.startsWith("unc_confirm_hint:")) {
    const parts = data.split(":");
    const plat = parts[1] || "";
    const pkgId = parts[2] || "";
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text: `🔎 لتأكيد نجاح النشر على ${plat.toUpperCase()} للحزمة #${pkgId} بعد التحقق من الحساب، أرسل الأمر:
/verify_pub ${pkgId} ${plat} <POST_ID>`,
    });
    return;
  }
  if (data.startsWith("unc_clear:")) {
    const parts = data.split(":");
    const plat = parts[1] || "";
    const pkgId = parts[2] || "";
    const res = await dispatchGithub(env, "resolve_uncertain", {
      chat_id: String(chatId),
      pkg_id: pkgId,
      platform: plat,
      outcome: "not_published",
      media_id: "",
    });
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text: res.ok
        ? `🔍 جاري تسجيل تأكيد عدم النشر على ${plat.toUpperCase()} للحزمة #${pkgId} وإتاحة زر الإعادة اليدوية لهذه المنصة فقط (بدون إعادة تلقائية)...`
        : `⚠️ تعذر إرسال تأكيد عدم النشر (${res.status}): ${res.detail || ""}`,
    });
    return;
  }

  if (data.startsWith("occ_cancel:")) {
    const occDate = data.split(":")[1] || "";
    if (!occDate) {
      await tgApi(env, "sendMessage", { chat_id: chatId, text: "⚠️ الإلغاء وصل من غير تاريخ — مفيش حاجة اتلغت." });
      return;
    }
    await tgApi(env, "sendMessage", { chat_id: chatId, text: `⏳ جاري إلغاء مناسبة ${occDate}...` });
    const res = await dispatchGithub(env, "occasion_cancel", { chat_id: String(chatId), date: occDate });
    if (!res.ok) {
      await tgApi(env, "sendMessage", { chat_id: chatId, text: `⚠️ تعذر إلغاء مناسبة ${occDate} (${res.status}): ${res.detail || ""}` });
    }
    return;
  }

  if (data.startsWith("part2:")) {
    const origPkg = data.split(":")[1] || "";
    await tgApi(env, "sendMessage", { chat_id: chatId, text: "🎬 جاري إنتاج الجزء الثاني من المنشور المنتشر — سيصلك للمعاينة خلال دقيقتين..." });
    const res = await dispatchGithub(env, "generate_content", {
      chat_id: String(chatId),
      content_format: "reel",
      part2_of: origPkg,
      auto_publish: "false",
      dry_run: "false",
    });
    if (!res.ok) {
      await tgApi(env, "sendMessage", { chat_id: chatId, text: `⚠️ تعذر بدء الجزء الثاني (${res.status}): ${res.detail || ""}` });
    }
    return;
  }

  if (data.startsWith("pub_menu:") || data.startsWith("pub_menu_text:")) {
    // خطوة اختيار المنصة بعد «نشر» — لا ترسل ولا تستدعي GitHub حتى يؤكد المستخدم المنصة (V4.38)
    const isText = data.startsWith("pub_menu_text:");
    const pkgId = data.split(":")[1] || "";
    const hasTgChannel = Boolean((env.TELEGRAM_CHANNEL_ID || "").trim());
    const rows = isText
      ? [
          [
            { text: "📘 تأكيد النشر على فيسبوك", callback_data: `pub:fb:${pkgId}` },
            { text: "↩️ رجوع", callback_data: `pub_back_text:${pkgId}` },
          ],
        ]
      : [
          [{ text: "🚀 إنستجرام + فيسبوك", callback_data: `pub:both:${pkgId}` }],
          [
            { text: "📸 إنستجرام فقط", callback_data: `pub:ig:${pkgId}` },
            { text: "📘 فيسبوك فقط", callback_data: `pub:fb:${pkgId}` },
          ],
          ...(hasTgChannel ? [[{ text: "📣 قناة تليجرام", callback_data: `pub:tg:${pkgId}` }]] : []),
          [{ text: "↩️ رجوع", callback_data: `pub_back:${pkgId}` }],
        ];
    if (isText && hasTgChannel) {
      rows.splice(1, 0, [{ text: "📣 قناة تليجرام", callback_data: `pub:tg:${pkgId}` }]);
    }
    const kb = { inline_keyboard: rows };
    await tgApi(env, "editMessageReplyMarkup", {
      chat_id: chatId,
      message_id: messageId,
      reply_markup: kb,
    });
    return;
  }

  if (data.startsWith("pub_back:") || data.startsWith("pub_back_text:")) {
    const isText = data.startsWith("pub_back_text:");
    const pkgId = data.split(":")[1] || "";
    const pubCb = isText ? `pub_menu_text:${pkgId}` : `pub_menu:${pkgId}`;
    await tgApi(env, "editMessageReplyMarkup", {
      chat_id: chatId,
      message_id: messageId,
      reply_markup: {
        inline_keyboard: [
          [{ text: "🚀 نشر", callback_data: pubCb }],
          [
            { text: "🗑️ ارفض الفكرة", callback_data: `reject:${pkgId}` },
            { text: "🔁 أعد صياغة نفس الفكرة", callback_data: `rephrase:${pkgId}` },
          ],
        ],
      },
    });
    return;
  }

  if (data.startsWith("resume_voice:")) {
    // زر استكمال تجهيز نفس الريل بالصوت المؤهّل فقط (للتجهيز وليس للنشر — V4.35)
    const pkgId = data.split(":")[1] || "";
    await tgApi(env, "editMessageReplyMarkup", {
      chat_id: chatId,
      message_id: messageId,
      reply_markup: { inline_keyboard: [[{ text: "⏳ جاري استكمال تجهيز نفس الريل بالصوت المؤهّل...", callback_data: "noop" }]] },
    });
    const res = await dispatchGithub(env, "resume_voice_reel", {
      chat_id: String(chatId),
      pkg_id: pkgId,
    });
    if (!res.ok) {
      await tgApi(env, "editMessageReplyMarkup", {
        chat_id: chatId,
        message_id: messageId,
        reply_markup: { inline_keyboard: [[{ text: "🎙️ كمّل تجهيز نفس الريل", callback_data: `resume_voice:${pkgId}` }]] },
      });
      await tgApi(env, "sendMessage", { chat_id: chatId, text: `⚠️ تعذر إرسال طلب استكمال تجهيز الريل #${pkgId} (${res.status}): ${res.detail || ""}` });
    }
    return;
  }

  if (data.startsWith("approve_ver:")) {
    const pkgId = data.split(":")[1] || "";
    if (!pkgId) return;
    await tgApi(env, "editMessageReplyMarkup", {
      chat_id: chatId,
      message_id: messageId,
      reply_markup: { inline_keyboard: [[{ text: "⏳ جاري تسجيل الموافقة...", callback_data: "noop" }]] },
    });
    const res = await dispatchGithub(env, "approve_version", { chat_id: String(chatId), pkg_id: pkgId });
    if (!res.ok) {
      await tgApi(env, "sendMessage", { chat_id: chatId, text: "⚠️ تعذر تسجيل الموافقة، جرّب تاني." });
    }
    return;
  }

  if (data.startsWith("pub:")) {
    const parts = data.split(":");
    const target = parts[1] || "both";
    const pkgId = parts[2] || "";
    const pubKey = `${target}:${pkgId}`;
    if (isDuplicatePublishClick(pubKey)) {
      return;
    }

    const liveCaption = cb.message.caption || cb.message.text || "";
    const existingStr = JSON.stringify(cb.message.reply_markup || {});
    let alreadyPublished = "";
    if (existingStr.includes("تم النشر على إنستجرام")) alreadyPublished = "ig";
    else if (existingStr.includes("تم النشر على فيسبوك")) alreadyPublished = "fb";

    const labelMap = { ig: "إنستجرام", fb: "فيسبوك", tg: "قناة تليجرام", both: "إنستجرام + فيسبوك" };
    await tgApi(env, "editMessageReplyMarkup", {
      chat_id: chatId,
      message_id: messageId,
      reply_markup: { inline_keyboard: [[{ text: `⏳ جاري النشر على ${labelMap[target] || target}...`, callback_data: "noop" }]] },
    });

    const res = await dispatchGithub(env, "publish_package", {
      chat_id: String(chatId),
      message_id: String(messageId),
      pkg_id: pkgId,
      target,
      override_caption: liveCaption.slice(0, 3800),
      already_published: alreadyPublished,
    });

    if (!res.ok) {
      RECENT_PUB_LOCKS.delete(pubKey);
      if (cb.message.reply_markup) {
        await tgApi(env, "editMessageReplyMarkup", { chat_id: chatId, message_id: messageId, reply_markup: cb.message.reply_markup });
      }
      await tgApi(env, "sendMessage", { chat_id: chatId, text: `⚠️ تعذر إرسال أمر النشر (${res.status}): ${res.detail || ""}` });
    }
    return;
  }

  if (data.startsWith("rephrase:")) {
    // V4.55 (بند 2): «أعد صياغة نفس الفكرة» — الحزمة تتشال وتتولد من جديد بنفس الفكرة بزاوية مختلفة،
    // والفكرة تفضل حية (مش مرفوضة) ورقم الحلقة يترجع زي الرفض بالظبط.
    const pkgId = data.split(":")[1] || "";
    if (!pkgId) {
      await tgApi(env, "sendMessage", { chat_id: chatId, text: "⚠️ معرّف الحزمة ناقص — مفيش إعادة صياغة." });
      return;
    }
    const resRp = await dispatchGithub(env, "rephrase_package", { chat_id: String(chatId), pkg_id: pkgId });
    if (!resRp.ok) {
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: `⚠️ تعذر إرسال أمر إعادة الصياغة (${resRp.status}): ${resRp.detail || ""}\nأُبقيت المعاينة زي ما هي لتتمكن من المحاولة تاني.`,
      });
      return;
    }
    const delRp = await tgApi(env, "deleteMessage", { chat_id: chatId, message_id: messageId });
    if (!delRp?.ok) {
      await tgApi(env, "editMessageReplyMarkup", {
        chat_id: chatId,
        message_id: messageId,
        reply_markup: { inline_keyboard: [[{ text: "🔁 جاري إعادة صياغة نفس الفكرة…", callback_data: "noop" }]] },
      });
    }
    return;
  }

  if (data.startsWith("reject:")) {
    const pkgId = data.split(":")[1] || "";
    // 1. نرسل أمر الرفض واسترجاع رقم الحلقة إلى GitHub أولاً!
    if (pkgId) {
      const res = await dispatchGithub(env, "reject_package", { chat_id: String(chatId), pkg_id: pkgId });
      if (!res.ok) {
        await tgApi(env, "sendMessage", {
          chat_id: chatId,
          text: `⚠️ تعذر إرسال أمر الرفض واسترجاع رقم الحلقة (${res.status}): ${res.detail || ""}\nأُبقيت المعاينة لتتمكن من المحاولة مرة أخرى دون ضياع الترقيم.`,
        });
        return;
      }
    }
    // 2. فقط بعد تأكيد استلام GitHub نحذف رسالة المعاينة من تليجرام
    const del = await tgApi(env, "deleteMessage", { chat_id: chatId, message_id: messageId });
    if (!del?.ok) {
      await tgApi(env, "editMessageReplyMarkup", {
        chat_id: chatId,
        message_id: messageId,
        reply_markup: { inline_keyboard: [[{ text: "🗑️ تم الرفض واسترجاع رقم الحلقة", callback_data: "noop" }]] },
      });
    }
    return;
  }

  if (data === "cancel_runs") {
    const repo = getRepoSlug(env);
    if (!repo || !env.GITHUB_TOKEN) {
      await tgApi(env, "sendMessage", { chat_id: chatId, text: "⚠️ تعذر فحص العمليات: GITHUB_REPO أو GITHUB_TOKEN غير مضبوط." });
      return;
    }
    const headers = { Authorization: `Bearer ${env.GITHUB_TOKEN}`, Accept: "application/vnd.github+json", "User-Agent": `HekayaX-Editorial-Worker-V${WORKER_VERSION}` };
    const r = await fetchWithTimeout(`https://api.github.com/repos/${repo}/actions/runs?per_page=10`, { headers }, 7000);
    if (!r.ok) {
      await tgApi(env, "sendMessage", { chat_id: chatId, text: `⚠️ فشل الاستعلام من GitHub (${r.status}) — تأكد من GITHUB_REPO وصلاحية Actions.` });
      return;
    }
    const d = await r.json();
    let count = 0;
    for (const run of d.workflow_runs || []) {
      if (run.status === "in_progress" || run.status === "queued") {
        await fetchWithTimeout(`https://api.github.com/repos/${repo}/actions/runs/${run.id}/cancel`, { method: "POST", headers }, 7000);
        count++;
      }
    }
    await tgApi(env, "editMessageText", {
      chat_id: chatId,
      message_id: messageId,
      text: count > 0 ? `🛑 تم إيقاف ${count} عملية جارية.` : "✅ لا توجد عمليات نشطة لإيقافها.",
    });
  }
}

async function sendStatus(chatId, env) {
  const repo = getRepoSlug(env);
  if (!repo || !env.GITHUB_TOKEN) {
    await tgApi(env, "sendMessage", { chat_id: chatId, text: "⚠️ GITHUB_REPO أو GITHUB_TOKEN غير مضبوط في Cloudflare Worker." });
    return;
  }
  const r = await fetchWithTimeout(
    `https://api.github.com/repos/${repo}/actions/runs?per_page=5`,
    { headers: { Authorization: `Bearer ${env.GITHUB_TOKEN}`, Accept: "application/vnd.github+json", "User-Agent": `HekayaX-Editorial-Worker-V${WORKER_VERSION}` } },
    7000
  );
  if (!r.ok) {
    await tgApi(env, "sendMessage", { chat_id: chatId, text: `⚠️ تعذر الاتصال بـ GitHub Actions (${r.status}) — راجع GITHUB_REPO وGITHUB_TOKEN.` });
    return;
  }
  const d = await r.json();
  const active = (d.workflow_runs || []).filter((x) => x.status === "in_progress" || x.status === "queued");
  if (active.length === 0) {
    await tgApi(env, "sendMessage", { chat_id: chatId, text: "✅ لا توجد عمليات نشطة الآن على GitHub. جاري جلب تقرير الحالة التفصيلي..." });
  } else {
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text: `⏳ يوجد حالياً ${active.length} عملية نشطة على GitHub Actions.`,
      reply_markup: { inline_keyboard: [[{ text: "🛑 إيقاف العمليات فوراً", callback_data: "cancel_runs" }]] },
    });
  }
  await dispatchGithub(env, "status_report", { chat_id: String(chatId) });
}

