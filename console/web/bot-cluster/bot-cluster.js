const Ti = "forge.owner_token";
function Ii() {
  try {
    return sessionStorage.getItem(Ti) ?? "";
  } catch {
    return "";
  }
}
const Ci = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Cs}]/gu, Ai = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;
function So(e) {
  return e.replace(Ci, "");
}
function _a(e) {
  return Ai.test(e);
}
function os(e, t) {
  if (e.length <= t) return e;
  let n = Math.max(0, t - 1);
  const o = e.charCodeAt(n - 1);
  return n > 0 && o >= 55296 && o <= 56319 && (n -= 1), `${e.slice(0, n)}…`;
}
function Ei(e, t) {
  if (e.length <= t) return e;
  const n = Array.from(e);
  if (n.length <= t) return e;
  const o = Math.ceil((t - 1) / 2), a = t - 1 - o;
  return `${n.slice(0, o).join("")}…${a > 0 ? n.slice(n.length - a).join("") : ""}`;
}
const Li = ["active", "paused", "revoked", "unknown"], co = 1e3, $i = 2e3, Ri = 20, Pi = 5e3, Ni = 256, Bi = 256, Di = 512, Fi = 200;
function Qe(e) {
  return typeof e == "object" && e !== null && !Array.isArray(e);
}
function Q(e) {
  return { ok: !1, reason: e };
}
function as(e, t = Bi) {
  return os(So(e), t);
}
function To(e) {
  return e.length > 0 && e.length <= Ni && e !== "." && e !== ".." && !_a(e);
}
function ua(e) {
  return typeof e == "string" && To(e) ? e : null;
}
function rs(e) {
  return typeof e == "string" ? as(e) : null;
}
function mo(e) {
  const t = rs(e);
  return t !== null && t.length > 0 ? t : null;
}
function Je(e) {
  if (e === null) return { ok: !0, value: null };
  const t = rs(e);
  return t === null ? { ok: !1 } : { ok: !0, value: t };
}
function Se(e) {
  return typeof e == "number" && Number.isSafeInteger(e) && e >= 0 ? e : null;
}
function Oi(e) {
  return typeof e == "string" && Li.includes(e);
}
function ss(e) {
  if (!Qe(e)) return Q("bot is not an object");
  const t = ua(e.identity_card_id);
  if (t === null) return Q("identity_card_id missing or invalid");
  const n = Je(e.display_alias), o = Je(e.team_id), a = Je(e.last_heartbeat_at), r = Je(e.last_activity_at);
  if (!n.ok || !o.ok || !a.ok || !r.ok) return Q("string field invalid");
  const s = e.state;
  if (!Oi(s)) return Q("state invalid");
  const l = Se(e.active_runs), u = Se(e.max_active_runs), c = Se(e.pending_runs), y = Se(e.quarantined_slots), b = Se(e.unknown_effects);
  if (l === null || u === null || c === null || y === null || b === null)
    return Q("count field invalid");
  const w = e.stop_requested;
  return typeof w != "boolean" ? Q("stop_requested invalid") : {
    ok: !0,
    value: {
      identity_card_id: t,
      display_alias: n.value,
      team_id: o.value,
      state: s,
      active_runs: l,
      max_active_runs: u,
      pending_runs: c,
      quarantined_slots: y,
      unknown_effects: b,
      stop_requested: w,
      last_heartbeat_at: a.value,
      last_activity_at: r.value
    }
  };
}
function zi(e) {
  if (!Qe(e)) return Q("run is not an object");
  const t = mo(e.run_id), n = mo(e.state), o = Je(e.started_at), a = Je(e.ended_at), r = Je(e.attempt_state);
  return t === null || n === null || !o.ok || !a.ok || !r.ok ? Q("run field invalid") : {
    ok: !0,
    value: { run_id: t, state: n, started_at: o.value, ended_at: a.value, attempt_state: r.value }
  };
}
function ji(e) {
  if (!Qe(e)) return Q("totals invalid");
  const t = Se(e.bots), n = Se(e.active_runs), o = Se(e.quarantined_slots), a = Se(e.unknown_effects);
  return t === null || n === null || o === null || a === null ? Q("totals field invalid") : { ok: !0, value: { bots: t, active_runs: n, quarantined_slots: o, unknown_effects: a } };
}
function Ui(e) {
  if (e === void 0) return { ok: !0, value: null };
  if (!Qe(e)) return Q("page invalid");
  const t = Se(e.limit), n = Se(e.total_visible), o = e.next_cursor;
  return t === null || t < 1 || t > Fi || n === null ? Q("page field invalid") : o !== null && !(typeof o == "string" && o.length > 0 && o.length <= Di && !_a(o)) ? Q("next_cursor invalid") : { ok: !0, value: { limit: t, next_cursor: o, total_visible: n } };
}
function Hi(e) {
  if (!Qe(e)) return Q("body is not an object");
  const t = mo(e.generated_at);
  if (t === null) return Q("generated_at invalid");
  const n = e.bots;
  if (!Array.isArray(n)) return Q("bots is not an array");
  if (n.length > $i) return Q("too many bots in one response");
  const o = [], a = /* @__PURE__ */ new Set();
  for (const u of n) {
    const c = ss(u);
    if (!c.ok) return Q(`bot rejected: ${c.reason}`);
    if (a.has(c.value.identity_card_id)) return Q("duplicate identity_card_id");
    a.add(c.value.identity_card_id), o.push(c.value);
  }
  const r = ji(e.totals);
  if (!r.ok) return Q(r.reason);
  const s = e.limits;
  if (!Qe(s) || typeof s.configured != "boolean") return Q("limits invalid");
  const l = Ui(e.page);
  return l.ok ? l.value !== null && o.length > l.value.limit ? Q("more rows than page.limit") : {
    ok: !0,
    value: { generated_at: t, bots: o, totals: r.value, limits: { configured: s.configured }, page: l.value }
  } : Q(l.reason);
}
function qi(e, t) {
  const n = ss(e);
  if (!n.ok) return Q(n.reason);
  if (n.value.identity_card_id !== t) return Q("identity_card_id mismatch");
  const a = e.recent_runs;
  if (!Array.isArray(a)) return Q("recent_runs is not an array");
  if (a.length > Ri) return Q("too many recent_runs");
  const r = [];
  for (const s of a) {
    const l = zi(s);
    if (!l.ok) return Q(`run rejected: ${l.reason}`);
    r.push(l.value);
  }
  return { ok: !0, value: { ...n.value, recent_runs: r } };
}
function Wi(e) {
  const t = Array.isArray(e) ? e : Qe(e) ? e.links : void 0;
  if (!Array.isArray(t)) return Q("links is not an array");
  if (t.length > Pi) return Q("too many links");
  const n = [];
  for (const o of t) {
    if (!Qe(o)) return Q("link is not an object");
    const a = ua(o.from), r = ua(o.to), s = mo(o.kind), l = Je(o.last_at);
    if (a === null || r === null || s === null || !l.ok) return Q("link field invalid");
    n.push({ from: a, to: r, kind: s, last_at: l.value });
  }
  return { ok: !0, value: n };
}
const Uo = "/api/v1/bot-cluster", is = "http://127.0.0.1:8201", Gi = 8e3, Ho = 4 * 1024 * 1024, cr = 100, fa = 12;
function Sa(e) {
  switch (e) {
    case 401:
      return "未认证：请先在页面顶部保存访问令牌。";
    case 403:
      return "无权访问该资源。";
    case 404:
      return "该 Bot 不存在或对当前身份不可见。";
    case 405:
      return "接口拒绝了该请求方法（面板只发 GET）。";
    case 422:
      return "接口拒绝了请求参数。";
    case 503:
      return "身份权威暂不可用，服务端按失败关闭处理，未返回任何数据。";
    default:
      return `服务端返回 HTTP ${e}。`;
  }
}
function ls(e) {
  if (typeof e != "string" || e.trim() !== e || /[\u0000-\u001f\u007f\\]/.test(e)) return null;
  if (e === "") return "";
  if (e.startsWith("//") || e.includes("?") || e.includes("#")) return null;
  if (e.startsWith("/")) {
    for (const n of e.split("/")) {
      let o;
      try {
        o = decodeURIComponent(n);
      } catch {
        return null;
      }
      if (o === "." || o === "..") return null;
    }
    return e.replace(/\/+$/, "");
  }
  let t;
  try {
    t = new URL(e);
  } catch {
    return null;
  }
  return t.protocol !== "http:" && t.protocol !== "https:" || t.username !== "" || t.password !== "" || t.hostname === "" ? null : t.origin + t.pathname.replace(/\/+$/, "");
}
const Ki = { kind: "config", status: 0, message: "接口地址（baseUrl）不合法，已拒绝发送任何请求。" }, Xi = { kind: "auth", status: 0, message: "无法读取访问令牌，未发送请求。" }, ao = { kind: "aborted", status: 0, message: "请求已取消。" }, Yi = { kind: "network", status: 0, message: "加载过程中出现意外错误。" };
function dr(e, t) {
  return new Promise((n, o) => {
    if (t.aborted) {
      e.catch(() => {
      }), o(new Error("aborted"));
      return;
    }
    const a = () => o(new Error("aborted"));
    t.addEventListener("abort", a, { once: !0 }), e.then(
      (r) => {
        t.removeEventListener("abort", a), n(r);
      },
      (r) => {
        t.removeEventListener("abort", a), o(r);
      }
    );
  });
}
function ur(e) {
  return e !== void 0 && e.aborted;
}
function Vi(e, t) {
  return e.bots === t.bots && e.active_runs === t.active_runs && e.quarantined_slots === t.quarantined_slots && e.unknown_effects === t.unknown_effects;
}
function kt(e) {
  return { ok: !1, failure: e };
}
function Ji(e, t) {
  const n = new Uint8Array(t);
  let o = 0;
  for (const a of e)
    n.set(a, o), o += a.length;
  return n;
}
class cs {
  baseUrl;
  fetchImpl;
  timeoutMs;
  getToken;
  constructor(t = {}) {
    this.baseUrl = ls(t.baseUrl ?? is), this.fetchImpl = t.fetchImpl ?? ((n, o) => globalThis.fetch(n, o)), this.timeoutMs = t.timeoutMs ?? Gi, this.getToken = t.getToken ?? Ii;
  }
  async listBots(t = {}) {
    const n = [];
    if (t.limit !== void 0 && n.push(`limit=${Math.max(1, Math.floor(t.limit))}`), t.cursor !== void 0) {
      if (_a(t.cursor)) return kt({ kind: "contract", status: 0, message: "分页游标不合法，未发送请求。" });
      n.push(`cursor=${encodeURIComponent(t.cursor)}`);
    }
    return this.get(`${Uo}/bots${n.length > 0 ? `?${n.join("&")}` : ""}`, Hi, t.signal);
  }
  /** The id is the identity_card_id and nothing else; "." / ".." and ids that cannot be encoded are refused before any request. */
  async getBot(t, n) {
    return To(t) ? this.get(`${Uo}/bots/${encodeURIComponent(t)}`, (o) => qi(o, t), n) : kt({ kind: "contract", status: 0, message: "身份卡 ID 不合法，未发送请求。" });
  }
  listLinks(t) {
    return this.get(`${Uo}/links`, Wi, t);
  }
  /**
   * Fetches pages in order (identity_card_id ascending, server side) until the server has no
   * more or MAX_BOTS bots are collected. Never truncates silently: the snapshot says how many
   * exist, how many arrived, whether fewer are shown and whether the server contradicted itself.
   * The signal cancels the page in flight and every page after it.
   */
  async listAllBots(t) {
    const n = (D) => t === void 0 ? D : { ...D, signal: t }, o = await this.listBots(n({ limit: cr }));
    if (!o.ok) return o;
    const a = o.data, r = [...a.bots], s = new Set(r.map((D) => D.identity_card_id)), l = /* @__PURE__ */ new Set();
    let u = a.page?.next_cursor ?? null, c = 1, y = !1;
    for (; u !== null && r.length < co && c < fa; ) {
      if (l.has(u)) return kt({ kind: "contract", status: 200, message: "分页游标重复，已中止。" });
      l.add(u);
      const D = await this.listBots(n({ limit: cr, cursor: u }));
      if (!D.ok) return D;
      c += 1, (!Vi(a.totals, D.data.totals) || (D.data.page?.total_visible ?? null) !== (a.page?.total_visible ?? null)) && (y = !0);
      for (const P of D.data.bots) {
        if (s.has(P.identity_card_id)) return kt({ kind: "contract", status: 200, message: "分页结果出现重复身份卡，已丢弃。" });
        s.add(P.identity_card_id), r.push(P);
      }
      u = D.data.page?.next_cursor ?? null;
    }
    const b = u !== null && r.length < co && c >= fa, w = r.length, _ = a.page !== null ? a.page.total_visible : w, L = a.page !== null ? Math.min(a.page.total_visible, a.totals.bots) : a.totals.bots, d = w > L, B = Math.max(_, w), A = r.slice(0, co);
    return {
      ok: !0,
      data: {
        generated_at: a.generated_at,
        bots: A,
        totals: a.totals,
        limits: a.limits,
        totalVisible: B,
        truncated: A.length < B,
        totalsMismatch: a.totals.bots !== _ || d || y,
        receivedCount: w,
        claimedTotal: L,
        overClaim: d,
        drift: y,
        pageCapped: b,
        degraded: []
      }
    };
  }
  async readBody(t, n) {
    const o = Number(t.headers.get("content-length"));
    if (Number.isFinite(o) && o > Ho)
      return n.abort(), t.body?.cancel().catch(() => {
      }), { tooLarge: !0 };
    const a = t.body;
    if (a === null || typeof a.getReader != "function") {
      const u = await t.text();
      return u.length > Ho ? { tooLarge: !0 } : { text: u };
    }
    const r = a.getReader(), s = [];
    let l = 0;
    for (; ; ) {
      const { done: u, value: c } = await r.read();
      if (u) break;
      if (l += c.byteLength, l > Ho)
        return n.abort(), r.cancel().catch(() => {
        }), { tooLarge: !0 };
      s.push(c);
    }
    return { text: new TextDecoder("utf-8").decode(Ji(s, l)) };
  }
  async get(t, n, o) {
    if (this.baseUrl === null) return kt(Ki);
    if (o?.aborted === !0) return kt(ao);
    try {
      return await this.getChecked(this.baseUrl, t, n, o);
    } catch {
      return ur(o) ? kt(ao) : kt(Yi);
    }
  }
  async getChecked(t, n, o, a) {
    const r = new Headers({ Accept: "application/json" });
    try {
      const w = this.getToken();
      typeof w == "string" && w && r.set("Authorization", `Bearer ${w}`);
    } catch {
      return kt(Xi);
    }
    const s = new AbortController(), l = new AbortController();
    let u = !1;
    const c = () => {
      s.abort(), l.abort();
    };
    a?.addEventListener("abort", c, { once: !0 });
    const y = setTimeout(() => {
      u = !0, c();
    }, this.timeoutMs), b = () => ur(a);
    try {
      let w;
      try {
        w = await dr(
          Promise.resolve(
            this.fetchImpl(t + n, {
              method: "GET",
              headers: r,
              mode: "cors",
              credentials: "omit",
              signal: s.signal
            })
          ),
          l.signal
        );
      } catch {
        return b() ? kt(ao) : kt(u ? { kind: "timeout", status: 0, message: "请求超时，未收到响应。" } : { kind: "network", status: 0, message: "无法连接到服务。" });
      }
      if (!w.ok)
        return w.body?.cancel().catch(() => {
        }), kt({ kind: "http", status: w.status, message: Sa(w.status) });
      let _;
      try {
        _ = await dr(this.readBody(w, s), l.signal);
      } catch {
        return b() ? kt(ao) : kt(u ? { kind: "timeout", status: 0, message: "读取响应超时。" } : { kind: "network", status: 0, message: "读取响应失败。" });
      }
      if ("tooLarge" in _) return kt({ kind: "contract", status: w.status, message: "响应体超过 4MB 上限，已中止并丢弃。" });
      if ("error" in _) return kt({ kind: "network", status: 0, message: "读取响应失败。" });
      let L;
      try {
        L = JSON.parse(_.text);
      } catch {
        return kt({ kind: "contract", status: w.status, message: "响应不是合法 JSON，已丢弃。" });
      }
      const d = o(L);
      return d.ok ? { ok: !0, data: d.value } : kt({ kind: "contract", status: w.status, message: "响应不符合只读契约，已丢弃，未渲染任何字段。" });
    } finally {
      clearTimeout(y), a?.removeEventListener("abort", c);
    }
  }
}
const ds = "/memory-gateway", ha = 200, Zi = 20, Qi = { required: 8e3, optional: 5e3 }, Sn = { kind: "aborted", status: 0, message: "请求已取消。" }, tl = { kind: "network", status: 0, message: "无法连接网关代理，未取得数据。" };
function cn(e) {
  return e !== void 0 && e.aborted;
}
function At(e) {
  return typeof e == "object" && e !== null && !Array.isArray(e);
}
function Ne(e) {
  return { ok: !1, failure: e };
}
function fr(e) {
  return { kind: "contract", status: 200, message: e };
}
function Ze(e) {
  return typeof e == "string" && To(e) ? e : null;
}
function De(e, t = 128) {
  if (typeof e != "string") return null;
  const n = as(e, t);
  return n.trim() === "" ? null : n;
}
function go(e) {
  return typeof e == "number" && Number.isSafeInteger(e) && e >= 0 ? e : null;
}
function el(e) {
  if (e === null) return "unknown";
  switch (e.toLowerCase()) {
    case "active":
      return "active";
    case "archived":
    case "revoked":
    case "deleted":
      return "revoked";
    case "paused":
    case "suspended":
    case "disabled":
      return "paused";
    default:
      return "unknown";
  }
}
function nl(e) {
  if (!At(e) || !Array.isArray(e.teams)) return null;
  const t = [];
  for (const n of e.teams) {
    if (!At(n)) return null;
    const o = Ze(n.id);
    if (o === null) return null;
    t.push({ id: o, name: De(n.name) });
  }
  return t;
}
function ol(e) {
  if (!Array.isArray(e)) return null;
  const t = [];
  for (const n of e) {
    if (!At(n)) return null;
    const o = Ze(n.id);
    if (o === null) return null;
    t.push({ id: o, name: De(n.name), role: De(n.role), status: De(n.status, 64) });
  }
  return t;
}
function al(e) {
  if (!At(e) || !At(e.leads)) return null;
  const t = /* @__PURE__ */ new Map();
  for (const [n, o] of Object.entries(e.leads)) {
    if (!At(o)) continue;
    const a = Ze(o.card_id);
    a !== null && t.set(n, a);
  }
  return t;
}
function rl(e) {
  if (!At(e) || !Array.isArray(e.teams)) return null;
  const t = /* @__PURE__ */ new Map();
  for (const n of e.teams) {
    if (!At(n) || !Array.isArray(n.cards)) return null;
    for (const o of n.cards) {
      if (!At(o)) continue;
      const a = Ze(o.id), r = go(o.memory_count);
      a !== null && r !== null && t.set(a, r);
    }
  }
  return { byCard: t, total: go(e.total) };
}
function sl(e) {
  if (!At(e) || !Array.isArray(e.api_keys)) return null;
  const t = /* @__PURE__ */ new Map();
  let n = 0, o = 0;
  for (const a of e.api_keys) {
    if (!At(a) || a.enabled !== !0) continue;
    n += 1;
    const r = Ze(a.identity_card_id);
    r !== null ? t.set(r, (t.get(r) ?? 0) + 1) : o += 1;
  }
  return { byCard: t, total: n, unbound: o };
}
function il(e) {
  if (!At(e) || !Array.isArray(e.recent_tool_calls)) return null;
  const t = e.summary, n = At(t) ? go(t.active_count) : null, o = [];
  for (const s of e.recent_tool_calls) {
    if (!At(s)) continue;
    const l = "identity_card_id" in s ? Ze(s.identity_card_id) : Ze(s.card_id);
    l !== null && o.push({
      cardId: l,
      at: De(s.at, 64),
      tool: De(s.tool, 64),
      ok: typeof s.ok == "boolean" ? s.ok : null,
      permission: De(s.permission_level, 32)
    });
  }
  let a = null;
  if (Array.isArray(e.by_card)) {
    a = /* @__PURE__ */ new Map();
    for (const s of e.by_card) {
      if (!At(s)) continue;
      const l = Ze(s.identity_card_id), u = go(s.active_count);
      l === null || u === null || a.set(l, {
        active: u,
        lastRequest: De(s.last_request_at, 64),
        lastHeartbeat: De(s.last_heartbeat_at, 64),
        lastActivity: De(s.last_activity_at, 64)
      });
    }
  }
  return { activeCount: n === null || n >= ha ? null : n, calls: o, byCard: a };
}
function pa(e) {
  return e === null ? Number.NaN : Date.parse(e);
}
function ll(e) {
  let t = null, n = Number.NEGATIVE_INFINITY;
  for (const o of e) {
    const a = pa(o.at);
    Number.isFinite(a) && a > n && (n = a, t = o.at);
  }
  return t;
}
function cl(e) {
  return [...e].sort((t, n) => {
    const o = pa(t.at), a = pa(n.at);
    return (Number.isFinite(a) ? a : 0) - (Number.isFinite(o) ? o : 0);
  }).slice(0, Zi).map((t) => ({
    run_id: t.tool ?? "工具调用",
    state: t.ok === !0 ? "成功" : t.ok === !1 ? "失败" : "—",
    started_at: t.at,
    ended_at: null,
    attempt_state: t.permission
  }));
}
const dl = { active: 0, lastRequest: null, lastHeartbeat: null, lastActivity: null };
function ul(e, t, n) {
  const o = n.live === null ? null : n.live.calls.filter((u) => u.cardId === e.id), a = n.live === null || n.live.byCard === null ? null : n.live.byCard.get(e.id) ?? dl, r = {
    identity_card_id: e.id,
    display_alias: e.name,
    team_id: t.id,
    team_name: t.name,
    state: el(e.status),
    active_runs: a === null ? null : a.active,
    max_active_runs: null,
    pending_runs: null,
    quarantined_slots: null,
    unknown_effects: null,
    stop_requested: null,
    last_heartbeat_at: a?.lastHeartbeat ?? null,
    last_activity_at: a?.lastActivity ?? (o === null ? null : ll(o))
  }, s = n.leads === null ? null : n.leads.get(t.id) ?? null, l = {
    card_name: e.name,
    role: e.role,
    team_name: t.name,
    raw_status: e.status,
    is_lead: n.leads === null ? null : s === e.id,
    key_count: n.keys === null ? null : n.keys.byCard.get(e.id) ?? 0,
    memory_count: n.memory === null ? null : n.memory.byCard.get(e.id) ?? null,
    recent_available: n.live !== null,
    last_request_at: a?.lastRequest ?? null
  };
  return { ...r, recent_runs: o === null ? [] : cl(o), gateway: l };
}
function fl(e) {
  return {
    identity_card_id: e.identity_card_id,
    display_alias: e.display_alias,
    team_id: e.team_id,
    team_name: e.gateway?.team_name ?? null,
    state: e.state,
    active_runs: e.active_runs,
    max_active_runs: e.max_active_runs,
    pending_runs: e.pending_runs,
    quarantined_slots: e.quarantined_slots,
    unknown_effects: e.unknown_effects,
    stop_requested: e.stop_requested,
    last_heartbeat_at: e.last_heartbeat_at,
    last_activity_at: e.last_activity_at
  };
}
function hl(e, t) {
  if (cn(t)) return Sn;
  if (At(e) && e.timeout === !0) return { kind: "timeout", status: 0, message: "网关未在时限内响应，未取得数据。" };
  const n = At(e) ? e.status : void 0;
  return typeof n == "number" && n > 0 ? { kind: "http", status: n, message: Sa(n) } : tl;
}
class ba extends cs {
  gatewayGet;
  /** Details from the last successful load; getBot() answers from here and never sends a request. */
  loaded = /* @__PURE__ */ new Map();
  /** Key facts from the last successful key read; auto ticks reuse them instead of re-reading the key list. */
  keysCache = null;
  timeouts;
  autoTickPending = !1;
  /** Teams of the last successful load (includes teams that have no identity card). */
  lastTeams = [];
  constructor(t, n = Qi) {
    super({ baseUrl: ds }), this.gatewayGet = t, this.timeouts = n;
  }
  /**
   * One GET with a hard limit. The request is aborted at the limit and the call settles even if the
   * request ignores the abort (a stalled connection must never keep the loading frame up).
   */
  call(t, n, o) {
    const a = new AbortController(), r = () => a.abort();
    cn(n) ? a.abort() : n?.addEventListener("abort", r, { once: !0 });
    let s;
    const l = new Promise((c, y) => {
      s = setTimeout(() => {
        a.abort(), y(Object.assign(new Error("timeout"), { timeout: !0 }));
      }, o);
    });
    let u;
    try {
      u = Promise.resolve(this.gatewayGet(t, { signal: a.signal }));
    } catch (c) {
      u = Promise.reject(c);
    }
    return Promise.race([u, l]).finally(() => {
      s !== void 0 && clearTimeout(s), n?.removeEventListener("abort", r);
    });
  }
  /** Set by the auto-refresh tick right before refresh(); listAllBots reads it synchronously. */
  /** Team list of the last successful load, as a copy. Empty before the first load. Read-only; no request. */
  loadedTeams() {
    return this.lastTeams.map((t) => ({ id: t.id, name: t.name }));
  }
  markAutoTick() {
    this.autoTickPending = !0;
  }
  clearAutoTick() {
    this.autoTickPending = !1;
  }
  /**
   * The I9 list endpoint is not part of the gateway source. Refused without any request, so it can
   * never reach /api/v1/bot-cluster or read the I9 token.
   */
  async listBots() {
    return { ok: !1, failure: { kind: "contract", status: 0, message: "网关数据源不提供该接口，未发送请求。" } };
  }
  /**
   * Loads teams and their cards (required: a failure fails the whole refresh, so no bot is silently
   * missing), then the optional facts (leads, memory counts, keys, live activity). A failed optional
   * source leaves its fields null and is named in `degraded`.
   */
  async listAllBots(t) {
    const n = this.autoTickPending;
    if (this.autoTickPending = !1, cn(t)) return Ne(Sn);
    const o = [], a = async (A, D, P) => {
      try {
        const W = P(await this.call(D, t, this.timeouts.optional));
        return W === null && o.push(A), W;
      } catch {
        return o.push(A), null;
      }
    };
    let r, s;
    try {
      const A = nl(await this.call("/api/teams", t, this.timeouts.required));
      if (A === null) return Ne(fr("团队列表不符合网关结构，已丢弃，未渲染任何 Bot。"));
      if (cn(t)) return Ne(Sn);
      r = A, this.lastTeams = A, s = [];
      for (const D of r) {
        const P = ol(await this.call(`/api/teams/${encodeURIComponent(D.id)}/identity-cards`, t, this.timeouts.required));
        if (P === null) throw Object.assign(new Error("cards shape"), { status: 200, shape: !0 });
        if (cn(t)) return Ne(Sn);
        s.push({ team: D, cards: P });
      }
    } catch (A) {
      return At(A) && A.shape === !0 ? Ne(fr("身份卡列表不符合网关结构，已丢弃，未渲染任何 Bot。")) : Ne(hl(A, t));
    }
    const l = await a("队长标记", "/api/identity-admin/leads", al), u = await a("记忆数", "/api/memory/assets", rl);
    let c;
    n && this.keysCache !== null ? c = this.keysCache : (c = await a("Key 数", "/api/api-keys", sl), this.keysCache = c);
    const y = await a("最近活动与在飞", `/api/agent/live?limit=${ha}&tool_calls=${ha}`, il);
    if (cn(t)) return Ne(Sn);
    const b = { leads: l, memory: u, keys: c, live: y }, w = [], _ = /* @__PURE__ */ new Set();
    for (const { team: A, cards: D } of s)
      for (const P of D)
        _.has(P.id) || (_.add(P.id), w.push(ul(P, A, b)));
    const L = w.length, d = w.slice(0, co);
    this.loaded = new Map(d.map((A) => [A.identity_card_id, A]));
    const B = { bots: L, active_runs: y === null ? null : y.activeCount, quarantined_slots: null, unknown_effects: null };
    return {
      ok: !0,
      data: {
        generated_at: (/* @__PURE__ */ new Date()).toISOString(),
        bots: d.map(fl),
        totals: B,
        // The gateway has no concurrency-cap configuration to report.
        limits: { configured: !1 },
        gateway: {
          teams: r.length,
          keyTotal: c === null ? null : c.total,
          memoryTotal: u === null ? null : u.total,
          keyUnbound: c === null ? null : c.unbound
        },
        totalVisible: L,
        truncated: d.length < L,
        totalsMismatch: !1,
        receivedCount: L,
        claimedTotal: L,
        overClaim: !1,
        drift: !1,
        pageCapped: !1,
        degraded: o
      }
    };
  }
  /** The gateway has no link graph; the panel draws no edges. */
  async listLinks() {
    return { ok: !0, data: [] };
  }
  /** Answers from the last successful list load. A card not in that load is "not visible", never a request. */
  async getBot(t, n) {
    if (!To(t)) return Ne({ kind: "contract", status: 0, message: "身份卡 ID 不合法，未发送请求。" });
    if (cn(n)) return Ne(Sn);
    const o = this.loaded.get(t);
    return o === void 0 ? Ne({ kind: "http", status: 404, message: Sa(404) }) : { ok: !0, data: o };
  }
}
function T(e, t = {}, n = []) {
  const o = document.createElement(e);
  if (t.cls !== void 0 && (o.className = t.cls), t.text !== void 0 && (o.textContent = t.text), t.attrs !== void 0)
    for (const [a, r] of Object.entries(t.attrs)) o.setAttribute(a, r);
  for (const a of n)
    a != null && o.append(typeof a == "string" ? document.createTextNode(a) : a);
  return o;
}
function ln(e, t) {
  t ? e.setAttribute("hidden", "") : e.removeAttribute("hidden");
}
const pl = 5;
class bl {
  startX = 0;
  startY = 0;
  active = !1;
  moved = !1;
  threshold;
  constructor(t = pl) {
    this.threshold = t;
  }
  get isActive() {
    return this.active;
  }
  get isDragging() {
    return this.active && this.moved;
  }
  down(t, n) {
    this.startX = t, this.startY = n, this.active = !0, this.moved = !1;
  }
  /** Returns true once the pointer has travelled far enough to count as a drag. */
  move(t, n) {
    return this.active ? (!this.moved && Math.hypot(t - this.startX, n - this.startY) > this.threshold && (this.moved = !0), this.moved) : !1;
  }
  /** A release after a drag is never a click, even if it ends on a node. */
  up() {
    if (!this.active) return null;
    const t = this.moved ? "drag" : "click";
    return this.active = !1, this.moved = !1, t;
  }
  cancel() {
    this.active = !1, this.moved = !1;
  }
}
const ml = { focus: null, detail: null };
function gl(e, t) {
  switch (t.type) {
    case "nodeClick":
      return e.detail !== null ? e : e.focus === t.key ? { focus: t.key, detail: t.key } : { focus: t.key, detail: null };
    case "blankClick":
      return e.detail !== null || e.focus === null ? e : { focus: null, detail: null };
    case "escape":
      return e.detail !== null ? { focus: e.focus, detail: null } : e.focus !== null ? { focus: null, detail: null } : e;
    case "dataChanged": {
      const n = e.focus !== null && t.visibleKeys.has(e.focus) ? e.focus : null, o = e.detail !== null && t.visibleKeys.has(e.detail) ? e.detail : null;
      return n === e.focus && o === e.detail ? e : { focus: n, detail: o };
    }
  }
}
function yl(e, t, n) {
  let o = null;
  for (const a of e) {
    const r = a.r * 1.25 + 3;
    Math.hypot(t - a.x, n - a.y) <= r && (o === null || a.depth < o.depth) && (o = a);
  }
  return o === null ? null : o.key;
}
const hr = 12, uo = 300, Tn = 78, ro = 74, vl = 0.08, wl = 40;
function yo(e, t) {
  return e < t ? -1 : e > t ? 1 : 0;
}
function xl(e) {
  return [...e].sort((t, n) => {
    if (t.team !== n.team) {
      if (t.team === null) return 1;
      if (n.team === null) return -1;
      const o = yo(t.team, n.team);
      if (o !== 0) return o;
    }
    return yo(t.key, n.key);
  });
}
function us(e, t, n, o) {
  return t.map((a, r) => Math.max(a * n, (e[r] ?? 1) * wl / o));
}
function kl(e, t, n, o) {
  const a = (l) => us(e, t, n, l).reduce((u, c) => u + c, 0) <= n + 1e-9;
  if (a(o)) return o;
  let r = o, s = o * 2;
  for (; !a(s) && s < o * 1e6; ) s *= 2;
  for (let l = 0; l < 60; l += 1) {
    const u = (r + s) / 2;
    a(u) ? s = u : r = u;
  }
  return s;
}
function Ml(e, t, n, o) {
  const a = /* @__PURE__ */ new Map();
  for (const P of e) {
    let W = a.get(P.team);
    W === void 0 && (W = { label: P.teamLabel ?? null, list: [] }, a.set(P.team, W)), W.list.push(P);
  }
  const r = [...a.entries()].sort(([P], [W]) => P === W ? 0 : P === null ? 1 : W === null ? -1 : yo(P, W)), s = e.length, l = r.length > 1 ? vl : 0, u = Math.PI * 2 - l * r.length, c = r.map(([, P]) => s === 0 ? 0 : P.list.length / s), y = r.map(([, P]) => Math.min(t, P.list.length)), b = s === 0 ? n : kl(y, c, u, n), w = s === 0 ? [] : us(y, c, u, b), _ = w.reduce((P, W) => P + W, 0), L = _ > 0 ? (u - _) / _ : 0;
  let d = -Math.PI / 2;
  const B = [], A = [];
  let D = 0;
  for (let P = 0; P < r.length; P += 1) {
    const [W, X] = r[P], st = (w[P] ?? 0) * (1 + L), j = d, ut = d + st;
    d = ut + l;
    const mt = [...X.list].sort((ft, gt) => yo(ft.key, gt.key)), St = Math.ceil(mt.length / t);
    D = Math.max(D, St);
    for (let ft = 0; ft < St; ft += 1) {
      const gt = ft * t, Rt = Math.min(t, mt.length - gt), oe = st / Rt;
      for (let Et = 0; Et < Rt; Et += 1) {
        const Pt = mt[gt + Et], Nt = j + oe * (Et + 0.5);
        B.push({
          key: Pt.key,
          team: Pt.team,
          level: ft,
          slot: Et,
          count: Rt,
          angle: Nt,
          x: Math.cos(Nt) * b,
          y: ft * o,
          z: Math.sin(Nt) * b
        });
      }
      if (st > 0.02) {
        const Et = { level: ft, team: W, a0: j + 0.01, a1: ut - 0.01 };
        X.label !== null && X.label !== "" && (Et.label = X.label), A.push(Et);
      }
    }
  }
  return { nodes: B, levels: D, arcs: A, radius: b };
}
function pr(e, t = {}) {
  const n = Math.max(1, Math.min(hr, Math.floor(t.perRing ?? hr))), o = t.radius ?? uo, a = t.levelStep ?? Tn;
  if (t.grouped === !0) return Ml(e, n, o, a);
  const r = xl(e), s = r.length === 0 ? 0 : Math.ceil(r.length / n), l = [];
  for (let u = 0; u < r.length; u += 1) {
    const c = r[u], y = Math.floor(u / n), b = u - y * n, w = Math.min(n, r.length - y * n), _ = -Math.PI / 2 + Math.PI * 2 * b / w;
    l.push({
      key: c.key,
      team: c.team,
      level: y,
      slot: b,
      count: w,
      angle: _,
      x: Math.cos(_) * o,
      y: y * a,
      z: Math.sin(_) * o
    });
  }
  return { nodes: l, levels: s, arcs: _l(l), radius: o };
}
function _l(e) {
  const t = [];
  let n = null;
  const o = () => {
    if (n === null) return;
    const a = Math.PI / n.first.count;
    t.push({ level: n.level, team: n.team, a0: n.first.angle - a, a1: n.last.angle + a }), n = null;
  };
  for (const a of e)
    n !== null && n.level === a.level && n.team === a.team ? n.last = a : (o(), n = { level: a.level, team: a.team, first: a, last: a });
  return o(), t;
}
const Sl = "(prefers-reduced-motion: reduce)";
function Tl(e, t) {
  if (e === null) return { reduced: !0, dispose: () => {
  } };
  const n = e(Sl), o = () => t();
  return n.addEventListener?.("change", o), {
    get reduced() {
      return n.matches;
    },
    dispose: () => n.removeEventListener?.("change", o)
  };
}
const Il = 0.15, Cl = 2.6;
function Al(e) {
  return e <= 0 ? 0 : Math.max(1, Math.ceil(e * Il));
}
function El(e, t) {
  let n = (Math.imul(e ^ 2654435761, 2246822507) ^ Math.imul(t + 2135587861, 3266489909)) >>> 0;
  return n = Math.imul(n ^ n >>> 15, 739982445) >>> 0, n = Math.imul(n ^ n >>> 12, 695872825) >>> 0, (n ^ n >>> 15) >>> 0;
}
function Ll(e, t, n = Cl) {
  const o = Al(e);
  if (o === 0) return [];
  const a = Math.floor(t / n), r = (t - a * n) / n, s = Math.sin(Math.PI * r) * 0.85, l = /* @__PURE__ */ new Set();
  for (let u = 0; l.size < o && u < o * 8; u += 1) l.add(El(a, u) % e);
  return [...l].map((u) => ({ index: u, progress: r, strength: s }));
}
const $l = 195, Rl = 40, qo = [58, 74, 64, 80], br = [38, 26, 46], Pl = { h: 214, s: 10, l: 66 };
function Wo(e) {
  const t = [...new Set(e.filter((o) => o !== null))].sort((o, a) => o < a ? -1 : o > a ? 1 : 0), n = /* @__PURE__ */ new Map();
  return t.forEach((o, a) => {
    const r = t.length <= 1 ? 0.5 : a / (t.length - 1);
    n.set(o, {
      h: Math.round($l + Rl * r),
      s: br[Math.floor(a / qo.length) % br.length],
      l: qo[a % qo.length]
    });
  }), n.set(null, Pl), n;
}
const In = {
  active: "活跃",
  paused: "已暂停",
  revoked: "已撤销",
  unknown: "未知"
};
function mr(e) {
  const t = e.state === "unknown" || (e.quarantined_slots ?? 0) > 0;
  switch (e.state) {
    case "active":
      return { alpha: 1, glow: 1, saturation: 1, strike: !1, dashed: !1, warn: t, label: In.active };
    case "paused":
      return { alpha: 0.46, glow: 0.3, saturation: 0.8, strike: !1, dashed: !1, warn: t, label: In.paused };
    case "revoked":
      return { alpha: 0.5, glow: 0, saturation: 0, strike: !0, dashed: !1, warn: t, label: In.revoked };
    case "unknown":
      return { alpha: 0.85, glow: 0.6, saturation: 0.9, strike: !1, dashed: !0, warn: !0, label: In.unknown };
  }
}
function Nl(e) {
  const t = [], n = e.quarantined_slots ?? 0, o = e.unknown_effects ?? 0;
  return n > 0 && t.push({ kind: "quarantine", value: n, label: `隔离槽位 ${n}` }), o > 0 && t.push({ kind: "unknown_effects", value: o, label: `未决 effect ${o}` }), t;
}
function Bl(e) {
  return e.max_active_runs === null || e.active_runs === null || e.max_active_runs <= 0 ? 0 : Math.max(0, Math.min(1, e.active_runs / e.max_active_runs));
}
function pt(e, t, n, o = 0) {
  const a = Math.max(0, Math.min(100, e.s * t)), r = Math.max(0, Math.min(100, e.l + o));
  return `hsla(${e.h}, ${a.toFixed(1)}%, ${r.toFixed(1)}%, ${Math.max(0, Math.min(1, n)).toFixed(3)})`;
}
const Dl = 300, gr = 24, yr = 1250, vr = 0.5, so = 15, Fl = 20;
function Hn(e, t, n, o, a) {
  if (a) return t;
  const r = 1 - Math.exp(-n * o), s = e + (t - e) * r;
  return Math.abs(t - s) < 1e-4 ? t : s;
}
function Ol(e) {
  let t = e >>> 0;
  return () => (t ^= t << 13, t >>>= 0, t ^= t >>> 17, t ^= t << 5, t >>>= 0, t / 4294967296);
}
function wr(e, t) {
  return os(So(e), t);
}
function xr(e, t) {
  return Ei(So(e), t);
}
function kr(e, t) {
  let n = 0;
  for (const o of e) n += (o.codePointAt(0) ?? 0) >= 11904 ? 1 : 0.6;
  return n * t;
}
function zl(e, t) {
  return e.x0 < t.x1 && t.x0 < e.x1 && e.y0 < t.y1 && t.y0 < e.y1;
}
function Go(e) {
  return Math.max(0.55, Math.min(1, 1 - e / 2400));
}
function Ko(e, t) {
  return e.measureText(t)?.width ?? t.length * 6;
}
class jl {
  canvas;
  ctx;
  reduced;
  width = 800;
  height = 520;
  dpr = 1;
  nodes = [];
  arcs = [];
  /** Ring radius of the current layout (RING_RADIUS unless the grouped layout had to widen it). */
  ring = uo;
  levels = 0;
  links = [];
  byKey = /* @__PURE__ */ new Map();
  litePath = !1;
  cameraDistance = yr;
  hover = null;
  focus = null;
  hoverAmt = /* @__PURE__ */ new Map();
  /** Nodes whose ambient (always-on) label fits without covering a nearer node's label. */
  labelOk = /* @__PURE__ */ new Set();
  yaw = 0.6;
  pitch = vr;
  zoom = 1;
  userZoom = 1;
  tx = 0;
  ty = 0;
  tz = 0;
  goalZoom = 1;
  goalTx = 0;
  goalTy = 0;
  goalTz = 0;
  lastMs = 0;
  timeS = 0;
  rotor = 0;
  energy = 0;
  projected = [];
  backdrop = null;
  backdropKey = "";
  stars;
  constructor(t, n) {
    this.canvas = t, this.ctx = t.getContext("2d"), this.reduced = n;
    const o = Ol(20261102);
    this.stars = Array.from({ length: 150 }, () => ({ u: o(), v: o(), d: 0.2 + o() * 0.8, a: 0.1 + o() * 0.3, big: o() > 0.9 }));
  }
  get lite() {
    return this.litePath;
  }
  setReduced(t) {
    this.reduced = t;
  }
  /** Event hook: raises the turbine speed for a moment (data refresh, selection, detail). */
  pulse(t = 1) {
    this.energy = Math.min(2, this.energy + t);
  }
  resize(t, n, o) {
    this.width = Math.max(200, Math.floor(t)), this.height = Math.max(160, Math.floor(n)), this.dpr = Math.max(1, Math.min(2, o)), this.canvas.width = Math.floor(this.width * this.dpr), this.canvas.height = Math.floor(this.height * this.dpr), this.backdropKey = "";
  }
  setData(t, n, o, a, r = uo) {
    const s = this.nodes.length === 0 || o !== this.levels;
    this.nodes = t, this.arcs = n, this.ring = r, this.levels = o, this.litePath = t.length > Dl, this.cameraDistance = yr + Math.max(0, o - 1) * Tn * 1.1, this.byKey = new Map(t.map((l) => [l.key, l])), this.links = a.filter((l) => l.from !== l.to && this.byKey.has(l.from) && this.byKey.has(l.to)), this.projected = [], this.retarget(), s && (this.tx = this.goalTx, this.ty = this.goalTy, this.tz = this.goalTz, this.zoom = this.goalZoom);
  }
  setHover(t) {
    this.hover = t;
  }
  setFocus(t) {
    this.focus = t, this.retarget();
  }
  /** Number of link lines that will be drawn (both ends visible). */
  get linkCount() {
    return this.links.length;
  }
  rotateBy(t, n) {
    this.yaw += t * 8e-3, this.pitch = Math.max(0.12, Math.min(1.2, this.pitch + n * 6e-3));
  }
  zoomBy(t) {
    this.userZoom = Math.max(0.35, Math.min(3.5, this.userZoom * t));
  }
  isAnimating() {
    return !this.reduced;
  }
  positions() {
    return this.projected.length === 0 && this.nodes.length > 0 && this.computeProjection(), this.projected;
  }
  hit(t, n) {
    return yl(this.positions(), t, n);
  }
  towerCenterY() {
    return (Math.max(1, this.levels) - 1) * Tn / 2;
  }
  retarget() {
    const t = this.focus === null ? void 0 : this.byKey.get(this.focus);
    t !== void 0 ? (this.goalTx = t.layout.x, this.goalTy = t.layout.y, this.goalTz = t.layout.z, this.goalZoom = 1.7) : (this.goalTx = 0, this.goalTy = this.towerCenterY(), this.goalTz = 0, this.goalZoom = 1), this.reduced && (this.tx = this.goalTx, this.ty = this.goalTy, this.tz = this.goalTz, this.zoom = this.goalZoom);
  }
  fitScale() {
    const t = 2 * (this.ring + ro) * 1.14, n = Math.max(0, this.levels - 1) * Tn, o = this.levels > 8 ? 1.3 : 1, a = (n * Math.cos(this.pitch) + 2 * (this.ring + ro) * Math.sin(this.pitch)) * o + 160;
    return Math.min(this.width / t, this.height / a) * 0.98;
  }
  project(t, n, o, a) {
    const r = t - this.tx, s = n - this.ty, l = o - this.tz, u = Math.cos(this.yaw), c = Math.sin(this.yaw), y = r * u + l * c, b = -r * c + l * u, w = Math.cos(this.pitch), _ = Math.sin(this.pitch), L = s * w + b * _, d = b * w - s * _, B = a * this.zoom * this.userZoom * (this.cameraDistance / Math.max(200, this.cameraDistance + d));
    return { x: this.width / 2 + y * B, y: this.height / 2 - L * B, scale: B, depth: d };
  }
  computeProjection() {
    const t = this.fitScale(), n = /* @__PURE__ */ new Map(), o = [];
    for (const a of this.nodes) {
      const r = this.project(a.layout.x, a.layout.y, a.layout.z, t);
      n.set(a.key, r), o.push({ key: a.key, x: r.x, y: r.y, r: Math.max(5, so * r.scale), depth: r.depth });
    }
    return this.projected = o, n;
  }
  /** Advance the camera and paint one frame. In reduced-motion mode it is called on demand only. */
  frame(t) {
    const n = this.lastMs === 0 ? 0.016 : Math.min(0.1, (t - this.lastMs) / 1e3);
    this.lastMs = t;
    const o = this.reduced;
    if (o || (this.timeS += n, this.yaw += n * (this.focus === null ? 0.08 : 0.3), this.rotor += n * (0.35 + this.energy * 2.2), this.energy *= Math.exp(-n * 0.9), this.energy < 0.01 && (this.energy = 0)), this.tx = Hn(this.tx, this.goalTx, n, 4.5, o), this.ty = Hn(this.ty, this.goalTy, n, 4.5, o), this.tz = Hn(this.tz, this.goalTz, n, 4.5, o), this.zoom = Hn(this.zoom, this.goalZoom, n, 4.5, o), this.litePath)
      for (const a of [this.hover, this.focus]) a !== null && this.hoverAmt.set(a, 1);
    else
      for (const a of this.nodes) {
        const r = a.key === this.hover || a.key === this.focus ? 1 : 0;
        this.hoverAmt.set(a.key, Hn(this.hoverAmt.get(a.key) ?? 0, r, n, 10, o));
      }
    this.draw();
  }
  draw() {
    const t = this.ctx;
    if (t === null) return;
    const n = this.computeProjection();
    t.setTransform(this.dpr, 0, 0, this.dpr, 0, 0), this.drawBackground(t);
    const o = this.fitScale();
    this.computeLabelSlots(n), this.drawTeamRings(t, o);
    const a = this.project(0, this.towerCenterY(), 0, o), r = this.drawSpokes(t, a, n);
    this.litePath || this.drawFlows(t, r);
    const s = [...this.nodes].sort((u, c) => (n.get(c.key)?.depth ?? 0) - (n.get(u.key)?.depth ?? 0));
    let l = !1;
    for (const u of s) {
      const c = n.get(u.key);
      c !== void 0 && (!l && c.depth < a.depth && (this.drawCore(t, a, o), l = !0), this.litePath ? this.drawNodeLite(t, u, c) : this.drawNode(t, u, c));
    }
    l || this.drawCore(t, a, o);
  }
  /**
   * Ambient labels (small clusters only) are placed nearest first; one that would cover an
   * already placed label is left out. Focus / hover labels are always drawn and reserve space first.
   */
  computeLabelSlots(t) {
    if (this.labelOk.clear(), this.litePath || this.nodes.length > gr) return;
    const n = (r, s) => {
      const l = Math.max(10, Math.min(13, 11 * s.scale * 1.4)), u = Math.max(5, so * s.scale) * 1.45, c = r.alias !== null && r.alias !== "" ? wr(r.alias, 20) : "", y = xr(r.key, 22), b = Math.max(kr(c, l), kr(y, Math.max(9, l - 2))), w = (c === "" ? 0 : l + 2) + Math.max(9, l - 2) + 2, _ = s.y + u + 3;
      return { x0: s.x - b / 2, x1: s.x + b / 2, y0: _, y1: _ + w };
    }, o = [], a = [];
    for (const r of this.nodes) {
      const s = t.get(r.key);
      s !== void 0 && (r.key === this.focus || r.key === this.hover || (this.hoverAmt.get(r.key) ?? 0) > 0.3 ? o.push(n(r, s)) : this.focus === null && a.push(r));
    }
    a.sort((r, s) => (t.get(r.key)?.depth ?? 0) - (t.get(s.key)?.depth ?? 0));
    for (const r of a) {
      const s = t.get(r.key);
      if (s === void 0) continue;
      const l = n(r, s);
      o.some((u) => zl(u, l)) || (o.push(l), this.labelOk.add(r.key));
    }
  }
  /** Static layer (gradient + nebula) is drawn once into an offscreen canvas and reused. */
  ensureBackdrop() {
    const t = `${this.width}x${this.height}@${this.dpr}`;
    if (this.backdrop !== null && this.backdropKey === t) return this.backdrop;
    if (typeof document > "u") return null;
    const n = document.createElement("canvas");
    n.width = Math.floor(this.width * this.dpr), n.height = Math.floor(this.height * this.dpr);
    const o = n.getContext("2d");
    if (o === null) return null;
    o.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    const a = this.width, r = this.height, s = o.createLinearGradient(0, 0, 0, r);
    s.addColorStop(0, "#04070e"), s.addColorStop(1, "#060a14"), o.fillStyle = s, o.fillRect(0, 0, a, r);
    const l = [
      [0.22, 0.3, 0.55, "hsla(214, 36%, 26%, 0.10)"],
      [0.78, 0.65, 0.5, "hsla(224, 30%, 24%, 0.08)"],
      [0.5, 0.95, 0.6, "hsla(205, 34%, 22%, 0.07)"]
    ];
    for (const [u, c, y, b] of l) {
      const w = o.createRadialGradient(u * a, c * r, 0, u * a, c * r, y * Math.max(a, r));
      w.addColorStop(0, b), w.addColorStop(1, "hsla(218, 30%, 20%, 0)"), o.fillStyle = w, o.fillRect(0, 0, a, r);
    }
    return this.backdrop = n, this.backdropKey = t, n;
  }
  drawBackground(t) {
    const n = this.width, o = this.height, a = this.ensureBackdrop();
    a !== null ? t.drawImage(a, 0, 0, n, o) : (t.fillStyle = "#050913", t.fillRect(0, 0, n, o));
    for (const r of this.stars) {
      const s = ((r.u * n + this.yaw * r.d * 46) % n + n) % n, l = r.v * o + (this.pitch - vr) * r.d * 40;
      t.fillStyle = `hsla(214, 30%, 82%, ${r.a * (0.5 + 0.5 * r.d)})`, t.fillRect(s, l, r.big ? 1.6 : 1, r.big ? 1.6 : 1);
    }
  }
  drawTeamRings(t, n) {
    const o = this.ring + ro, a = /* @__PURE__ */ new Map();
    for (const s of this.nodes) a.set(s.layout.team, s.color);
    t.lineCap = "round", t.setLineDash([]);
    const r = this.litePath ? 40 : 96;
    for (let s = 0; s < this.levels; s += 1) {
      const l = s * Tn;
      this.strokeArc(t, n, o, l, 0, Math.PI * 2, r, "hsla(215, 25%, 70%, 0.10)", 1), this.litePath || this.strokeArc(t, n, this.ring, l, 0, Math.PI * 2, 96, "hsla(215, 25%, 70%, 0.06)", 1);
    }
    for (const s of this.arcs) {
      const l = a.get(s.team);
      if (l === void 0) continue;
      const u = this.focus !== null && this.byKey.get(this.focus)?.layout.team !== s.team, c = Math.max(6, Math.ceil((s.a1 - s.a0) / (Math.PI * 2) * r));
      this.strokeArc(t, n, o, s.level * Tn, s.a0 + 0.02, s.a1 - 0.02, c, pt(l, 1, u ? 0.28 : 0.82), this.litePath ? 2 : 3), s.level === 0 && s.label !== void 0 && !u && this.drawArcLabel(t, n, s, pt(l, 1, 0.86));
    }
  }
  /** Team name set along the outer ring, following the arc; cut with an ellipsis when the sector is short. */
  drawArcLabel(t, n, o, a) {
    if (o.label === void 0 || o.label === "" || typeof t.measureText != "function" || typeof t.fillText != "function") return;
    const r = this.ring + ro + 22, s = (D) => this.project(Math.cos(D) * r, 0, Math.sin(D) * r, n), l = o.a1 - o.a0, u = 32;
    let c = 0, y = s(o.a0);
    for (let D = 1; D <= u; D += 1) {
      const P = s(o.a0 + l * D / u);
      c += Math.hypot(P.x - y.x, P.y - y.y), y = P;
    }
    if (c < 28) return;
    t.save(), t.font = "600 11px system-ui, sans-serif", t.textAlign = "center", t.textBaseline = "middle", t.fillStyle = a;
    let b = o.label, w = !1;
    for (; b.length > 1 && Ko(t, w ? `${b}…` : b) > c - 12; )
      b = b.slice(0, -1), w = !0;
    const _ = w ? `${b}…` : b, L = Ko(t, _), d = (o.a0 + o.a1) / 2, B = Math.cos(Math.atan2(s(d + 1e-3).y - s(d - 1e-3).y, s(d + 1e-3).x - s(d - 1e-3).x)) < 0;
    let A = 0;
    for (const D of _) {
      const P = Ko(t, D), W = (A + P / 2 - L / 2) * (B ? -1 : 1);
      A += P;
      const X = d + W / c * l, st = s(X), j = s(X + 1e-3), ut = s(X - 1e-3);
      let mt = Math.atan2(j.y - ut.y, j.x - ut.x);
      B && (mt += Math.PI), t.save(), t.translate(st.x, st.y), t.rotate(mt), t.fillText(D, 0, 0), t.restore();
    }
    t.restore();
  }
  strokeArc(t, n, o, a, r, s, l, u, c) {
    t.beginPath();
    for (let y = 0; y <= l; y += 1) {
      const b = r + (s - r) * y / l, w = this.project(Math.cos(b) * o, a, Math.sin(b) * o, n);
      y === 0 ? t.moveTo(w.x, w.y) : t.lineTo(w.x, w.y);
    }
    t.strokeStyle = u, t.lineWidth = c, t.stroke();
  }
  drawSpokes(t, n, o) {
    const a = [];
    if (t.setLineDash([]), t.lineWidth = 1, this.litePath) {
      t.strokeStyle = "hsla(214, 28%, 70%, 0.10)", t.beginPath();
      for (const r of this.nodes) {
        const s = o.get(r.key);
        s !== void 0 && (t.moveTo(n.x, n.y), t.lineTo(s.x, s.y));
      }
      return t.stroke(), a;
    }
    for (const r of this.nodes) {
      const s = o.get(r.key);
      if (s === void 0) continue;
      const l = this.focus === null || this.focus === r.key, u = Go(s.depth);
      t.strokeStyle = pt(r.color, r.style.saturation, (l ? this.focus === r.key ? 0.6 : 0.2 : 0.06) * u), t.beginPath(), t.moveTo(n.x, n.y), t.lineTo(s.x, s.y), t.stroke(), a.push({ a: n, b: s, color: pt(r.color, 1, 0.95, 12), related: this.focus === null || this.focus === r.key });
    }
    t.setLineDash([4, 5]);
    for (const r of this.links) {
      const s = o.get(r.from), l = o.get(r.to), u = this.byKey.get(r.from);
      if (s === void 0 || l === void 0 || u === void 0) continue;
      const c = this.focus !== null && (r.from === this.focus || r.to === this.focus);
      t.strokeStyle = pt(u.color, 1, this.focus === null ? 0.16 : c ? 0.3 : 0.04), t.beginPath(), t.moveTo(s.x, s.y), t.quadraticCurveTo((s.x + l.x) / 2 + (l.y - s.y) * 0.12, (s.y + l.y) / 2 - (l.x - s.x) * 0.12, l.x, l.y), t.stroke(), a.push({ a: s, b: l, color: pt(u.color, 1, 0.95, 12), related: this.focus === null || c });
    }
    return t.setLineDash([]), a;
  }
  /** While a node is focused only its own lines may carry a pulse. */
  drawFlows(t, n) {
    if (this.reduced) return;
    const o = this.focus === null ? n : n.filter((a) => a.related);
    if (o.length !== 0)
      for (const a of Ll(o.length, this.timeS)) {
        const r = o[a.index];
        if (r === void 0) continue;
        const s = a.progress, l = Math.max(0, s - 0.16), u = r.a.x + (r.b.x - r.a.x) * l, c = r.a.y + (r.b.y - r.a.y) * l, y = r.a.x + (r.b.x - r.a.x) * s, b = r.a.y + (r.b.y - r.a.y) * s, w = t.createLinearGradient(u, c, y, b);
        w.addColorStop(0, "hsla(210, 40%, 80%, 0)"), w.addColorStop(1, r.color.replace(/[\d.]+\)$/, `${(a.strength * 0.9).toFixed(3)})`)), t.strokeStyle = w, t.lineWidth = 1.8, t.beginPath(), t.moveTo(u, c), t.lineTo(y, b), t.stroke();
      }
  }
  /** Blades are drawn as swept 3-point polylines on a horizontal ring, then projected. */
  strokeBlades(t, n, o, a, r, s, l, u) {
    t.beginPath();
    for (let c = 0; c < a; c += 1) {
      const y = u + c / a * Math.PI * 2, b = (r + s) / 2, w = this.project(Math.cos(y) * r, o, Math.sin(y) * r, n), _ = this.project(Math.cos(y + l * 0.45) * b, o, Math.sin(y + l * 0.45) * b, n), L = this.project(Math.cos(y + l) * s, o, Math.sin(y + l) * s, n);
      t.moveTo(w.x, w.y), t.lineTo(_.x, _.y), t.lineTo(L.x, L.y);
    }
    t.stroke();
  }
  /** Small two-stage counter-rotating turbine: inner rotor, static stator ring, outer rotor, hub. */
  drawCore(t, n, o) {
    const a = this.towerCenterY(), r = this.ring / uo;
    if (t.setLineDash([]), !this.litePath) {
      const u = this.reduced ? 0 : this.rotor;
      t.lineWidth = 1, t.strokeStyle = "hsla(212, 32%, 62%, 0.5)", this.strokeArc(t, o, 34 * r, a, 0, Math.PI * 2, 48, "hsla(212, 30%, 60%, 0.35)", 1), this.strokeArc(t, o, 46 * r, a, 0, Math.PI * 2, 56, "hsla(212, 30%, 60%, 0.35)", 1), t.strokeStyle = "hsla(210, 36%, 70%, 0.55)", t.lineWidth = 1, this.strokeBlades(t, o, a, 14, 34 * r, 46 * r, 0, 0), t.strokeStyle = "hsla(208, 46%, 84%, 0.85)", t.lineWidth = 1.2, this.strokeBlades(t, o, a, 9, 14 * r, 33 * r, 0.7, u), t.strokeStyle = "hsla(212, 36%, 72%, 0.7)", this.strokeBlades(t, o, a, 15, 47 * r, 64 * r, -0.7, -u * 0.8), this.strokeArc(t, o, 64 * r, a, 0, Math.PI * 2, 56, "hsla(212, 30%, 60%, 0.3)", 1);
    }
    const s = Fl * 0.7 * n.scale * r, l = t.createRadialGradient(n.x - s * 0.3, n.y - s * 0.35, s * 0.1, n.x, n.y, s);
    l.addColorStop(0, "hsla(208, 40%, 94%, 0.98)"), l.addColorStop(0.5, "hsla(212, 40%, 70%, 0.9)"), l.addColorStop(1, "hsla(218, 38%, 34%, 0.95)"), t.fillStyle = l, t.beginPath(), t.arc(n.x, n.y, Math.max(3, s), 0, Math.PI * 2), t.fill();
  }
  drawLabel(t, n, o, a, r, s) {
    const l = Math.max(10, Math.min(13, 11 * o.scale * 1.4));
    t.textAlign = "center", t.textBaseline = "top";
    let u = o.y + a + 3;
    n.alias !== null && n.alias !== "" && (t.font = `${l}px system-ui, "Microsoft YaHei", sans-serif`, t.fillStyle = pt(n.color, 0.5, r * s, 22), t.fillText(wr(n.alias, 20), o.x, u), u += l + 2), t.font = `${Math.max(9, l - 2)}px ui-monospace, Consolas, monospace`, t.fillStyle = pt(n.color, 0.4, r * 0.8 * s, 14), t.fillText(xr(n.key, 22), o.x, u);
  }
  drawNodeLite(t, n, o) {
    const a = this.focus === n.key, r = this.focus !== null && !a, s = Math.max(3, so * o.scale * (a ? 1.3 : 1)), l = n.style.alpha * Go(o.depth) * (r ? 0.4 : 1);
    t.fillStyle = pt(n.color, n.style.saturation, 0.85 * l, 4), t.beginPath(), t.arc(o.x, o.y, s, 0, Math.PI * 2), t.fill(), (n.style.warn || n.badges.length > 0 || a || this.hover === n.key) && (t.setLineDash(n.style.warn ? [2.5, 3] : []), t.strokeStyle = pt(n.color, n.style.saturation, 0.95 * l, 20), t.lineWidth = 1.2, t.beginPath(), t.arc(o.x, o.y, s * 1.35, 0, Math.PI * 2), t.stroke(), t.setLineDash([])), (a || this.hover === n.key) && this.drawLabel(t, n, o, s * 1.4, 0.95, 1);
  }
  drawNode(t, n, o) {
    const a = this.hoverAmt.get(n.key) ?? 0, r = this.focus === n.key, s = this.focus !== null && !r, l = Go(o.depth), u = n.style.alpha * l * (s ? 0.4 : 1), c = Math.max(5, so * o.scale) * (1 + 0.22 * a), y = n.style.saturation;
    if (a > 0.01 && n.style.glow > 0) {
      const L = t.createRadialGradient(o.x, o.y, c * 0.8, o.x, o.y, c * 2.2);
      L.addColorStop(0, pt(n.color, y, 0.26 * a * n.style.glow, 6)), L.addColorStop(1, pt(n.color, y, 0)), t.fillStyle = L, t.beginPath(), t.arc(o.x, o.y, c * 2.2, 0, Math.PI * 2), t.fill();
    }
    t.fillStyle = `hsla(222, 45%, 6%, ${(0.92 * Math.max(0.5, u)).toFixed(3)})`, t.beginPath(), t.arc(o.x, o.y, c, 0, Math.PI * 2), t.fill();
    const b = t.createRadialGradient(o.x - c * 0.38, o.y - c * 0.42, c * 0.05, o.x, o.y, c);
    b.addColorStop(0, pt(n.color, y, 0.98 * u, 24)), b.addColorStop(0.45, pt(n.color, y, 0.72 * u, 4)), b.addColorStop(1, pt(n.color, y, 0.34 * u, -26)), t.fillStyle = b, t.beginPath(), t.arc(o.x, o.y, c, 0, Math.PI * 2), t.fill(), t.setLineDash(n.style.dashed ? [3, 3] : []), t.strokeStyle = pt(n.color, y, 0.95 * u, n.style.dashed ? 16 : 10), t.lineWidth = 1.5, t.stroke(), t.setLineDash([]);
    const w = c * 1.45;
    t.strokeStyle = pt(n.color, y, 0.2 * u), t.lineWidth = 1, t.beginPath(), t.arc(o.x, o.y, w, 0, Math.PI * 2), t.stroke(), n.util > 0 && (t.strokeStyle = pt(n.color, y, 0.9 * u, 8), t.lineWidth = 2.2, t.beginPath(), t.arc(o.x, o.y, w, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * n.util), t.stroke()), n.style.warn && (t.setLineDash([2.5, 3.5]), t.strokeStyle = pt(n.color, y, 0.95 * u, 20), t.lineWidth = 1.2, t.beginPath(), t.arc(o.x, o.y, c * 1.2, 0, Math.PI * 2), t.stroke(), t.setLineDash([])), n.style.strike && (t.strokeStyle = pt(n.color, 0, 0.8 * u), t.lineWidth = 1.4, t.beginPath(), t.moveTo(o.x - c * 1.05, o.y - c * 0.6), t.lineTo(o.x + c * 1.05, o.y + c * 0.6), t.stroke());
    for (const L of n.badges) this.drawBadge(t, n, L, o, c, u);
    (a > 0.3 || r || this.nodes.length <= gr && !s && this.labelOk.has(n.key)) && this.drawLabel(t, n, o, w, a > 0.3 || r ? 0.95 : 0.6, l);
  }
  drawBadge(t, n, o, a, r, s) {
    const l = Math.max(6, r * 0.5), u = a.x + r * 1.05, c = o.kind === "quarantine" ? a.y - r * 1.05 : a.y + r * 1.05;
    t.fillStyle = pt(n.color, 0.35, 0.96 * Math.max(0.6, s), 22), t.beginPath(), o.kind === "quarantine" ? t.arc(u, c, l, 0, Math.PI * 2) : (t.moveTo(u, c - l * 1.15), t.lineTo(u + l * 1.15, c), t.lineTo(u, c + l * 1.15), t.lineTo(u - l * 1.15, c), t.closePath()), t.fill(), t.fillStyle = "hsla(220, 40%, 12%, 0.95)", t.font = `bold ${Math.max(8, l * 1.15)}px system-ui, sans-serif`, t.textAlign = "center", t.textBaseline = "middle", t.fillText(o.value > 99 ? "99+" : String(o.value), u, c + 0.5);
  }
}
const Mr = "bc-style", Ul = `
.bc-root{--bc-bg:#04070e;--bc-text:#dfe8f5;--bc-dim:#8c9db3;--bc-line:rgba(150,178,215,.18);--bc-acc:hsl(214,38%,72%);
  --bc-glass:linear-gradient(180deg,rgba(170,198,235,.15) 0%,rgba(170,198,235,.045) 100%);
  position:relative;display:flex;flex-direction:column;min-height:560px;height:78vh;color:var(--bc-text);background:var(--bc-bg);
  border:1px solid var(--bc-line);border-radius:10px;overflow:hidden;font:13px/1.5 system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.bc-root *{box-sizing:border-box}
.bc-mono{font-family:ui-monospace,SFMono-Regular,"Cascadia Mono",Consolas,monospace}
.bc-top{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;padding:10px 14px;border-bottom:1px solid var(--bc-line);background:var(--bc-glass);
  backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);box-shadow:inset 0 1px 0 rgba(255,255,255,.2)}
.bc-top h2{margin:0;font-size:15px;font-weight:600;letter-spacing:.04em}
.bc-tag{font-size:11px;padding:1px 7px;border:1px solid var(--bc-line);border-radius:999px;color:var(--bc-dim)}
.bc-chips{display:flex;flex-wrap:wrap;gap:6px;margin-left:auto}
.bc-chip{font-size:12px;padding:2px 9px;border-radius:6px;border:1px solid var(--bc-line);background:rgba(170,198,235,.06);color:var(--bc-text)}
.bc-chip--warn{border-style:dashed;color:hsl(214,60%,88%);border-color:rgba(190,212,242,.5)}
.bc-btn{font:inherit;color:var(--bc-text);background:rgba(170,198,235,.1);border:1px solid var(--bc-line);border-radius:6px;padding:3px 11px;cursor:pointer}
.bc-btn:hover,.bc-btn:focus-visible{background:rgba(170,198,235,.2);outline:none;border-color:rgba(190,212,242,.5)}
.bc-body{position:relative;flex:1;display:flex;min-height:0}
.bc-stage{position:relative;flex:1;min-width:0}
.bc-canvas{position:absolute;inset:0;width:100%;height:100%;display:block;cursor:grab;touch-action:none}
.bc-canvas--hover{cursor:pointer}
.bc-overlay{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;pointer-events:none}
.bc-overlay .bc-msg{pointer-events:auto}
.bc-msg{max-width:420px;padding:16px 20px;text-align:center;border:1px solid var(--bc-line);border-radius:10px;background:var(--bc-glass);
  backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);box-shadow:inset 0 1px 0 rgba(255,255,255,.2)}
.bc-msg p{margin:0 0 8px}
.bc-hint{position:absolute;left:12px;bottom:8px;font-size:11px;color:var(--bc-dim);pointer-events:none}
.bc-side{position:relative;width:300px;flex:none;display:flex;flex-direction:column;border-left:1px solid var(--bc-line);background:var(--bc-glass);
  backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);box-shadow:inset 0 1px 0 rgba(255,255,255,.22)}
.bc-side--collapsed{width:46px}
.bc-side--collapsed .bc-side-body{display:none}
.bc-side-head{display:flex;align-items:center;gap:8px;padding:8px 10px;border-bottom:1px solid var(--bc-line)}
.bc-side-head .bc-btn{font-weight:600;min-width:30px}
.bc-side-body{display:flex;flex-direction:column;gap:8px;padding:8px 10px;min-height:0;flex:1}
.bc-input{font:inherit;color:var(--bc-text);background:rgba(4,7,14,.5);border:1px solid var(--bc-line);border-radius:6px;padding:4px 8px;width:100%}
.bc-input:focus-visible{outline:none;border-color:rgba(190,212,242,.6)}
.bc-legend{display:flex;flex-wrap:wrap;gap:4px 10px;font-size:11px;color:var(--bc-dim)}
.bc-sw{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:4px;vertical-align:baseline}
.bc-list{list-style:none;margin:0;padding:0;overflow:auto;flex:1;min-height:0}
.bc-row{display:flex;align-items:center;gap:6px;padding:3px 0;border-bottom:1px solid rgba(150,178,215,.08)}
.bc-row input{flex:none;accent-color:hsl(214,38%,62%)}
.bc-rowbtn{flex:1;min-width:0;display:flex;flex-direction:column;text-align:left;font:inherit;color:inherit;background:none;border:1px solid transparent;border-radius:6px;padding:2px 6px;cursor:pointer}
.bc-rowbtn:hover,.bc-rowbtn:focus-visible,.bc-rowbtn[aria-pressed="true"]{background:rgba(170,198,235,.12);border-color:var(--bc-line);outline:none}
.bc-alias{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bc-sub{font-size:11px;color:var(--bc-dim);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bc-row--hidden .bc-alias,.bc-row--hidden .bc-sub{opacity:.45}
.bc-detail{position:absolute;inset:0;z-index:5;display:flex;flex-direction:column;background:rgba(4,7,14,.92);backdrop-filter:blur(18px);-webkit-backdrop-filter:blur(18px)}
.bc-detail[hidden]{display:none}
.bc-detail-head{display:flex;align-items:center;gap:12px;padding:10px 16px;border-bottom:1px solid var(--bc-line);background:var(--bc-glass);box-shadow:inset 0 1px 0 rgba(255,255,255,.2)}
.bc-detail-head h2{margin:0;font-size:16px}
.bc-detail-body{padding:14px 18px;overflow:auto}
.bc-dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 18px;margin:0 0 18px}
.bc-dl dt{color:var(--bc-dim)}
.bc-dl dd{margin:0;overflow-wrap:anywhere}
.bc-table{width:100%;border-collapse:collapse;font-size:12px}
.bc-table th,.bc-table td{text-align:left;padding:4px 8px;border-bottom:1px solid var(--bc-line)}
.bc-table th{color:var(--bc-dim);font-weight:500}
.bc-banner{padding:6px 14px;font-size:12px;color:hsl(214,60%,88%);border-bottom:1px dashed rgba(190,212,242,.4);background:rgba(170,198,235,.08)}
.bc-banner[hidden],.bc-notice[hidden]{display:none}
.bc-notice{font-size:12px;padding:4px 8px;border:1px dashed rgba(190,212,242,.45);border-radius:6px;color:hsl(214,60%,88%)}
.bc-more{width:100%}
.bc-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
@media (prefers-reduced-motion:reduce){.bc-root *{animation:none!important;transition:none!important}}
@media (max-width:760px){.bc-side{width:220px}}
`, Hl = "forge.bot-cluster.hidden.v2", vo = 2e3;
function fs(e) {
  return `${Hl}:${e}`;
}
function ql(e, t) {
  if (e === null) return /* @__PURE__ */ new Set();
  try {
    const n = e.getItem(fs(t));
    if (n === null) return /* @__PURE__ */ new Set();
    const o = JSON.parse(n);
    if (!Array.isArray(o)) return /* @__PURE__ */ new Set();
    const a = /* @__PURE__ */ new Set();
    for (const r of o) {
      if (a.size >= vo) break;
      typeof r == "string" && r.length > 0 && r.length <= 256 && a.add(r);
    }
    return a;
  } catch {
    return /* @__PURE__ */ new Set();
  }
}
function Wl(e, t, n) {
  if (n.size > vo) return "too_many";
  if (e === null) return "unavailable";
  try {
    return e.setItem(fs(t), JSON.stringify([...n])), "saved";
  } catch {
    return "unavailable";
  }
}
function Gl() {
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}
const io = 200, Kl = 120, Xl = 300;
function Yl() {
  const e = globalThis.matchMedia;
  return typeof e == "function" ? (t) => e.call(globalThis, t) : null;
}
function dn(e) {
  return So(e);
}
function _e(e) {
  return e == null ? "—" : String(e);
}
function ma(e) {
  if (e == null) return "—";
  const t = new Date(e);
  return Number.isNaN(t.getTime()) ? "—" : [t.getHours(), t.getMinutes(), t.getSeconds()].map((n) => String(n).padStart(2, "0")).join(":");
}
function Xo(e) {
  if (e == null) return "—";
  const t = new Date(e);
  return Number.isNaN(t.getTime()) ? "—" : `${`${String(t.getMonth() + 1).padStart(2, "0")}-${String(t.getDate()).padStart(2, "0")}`} ${ma(e)}`;
}
function hs(e) {
  return e.length > 8 ? `${e.slice(0, 8)}…` : e;
}
function _r(e, t) {
  return t ? e.team_name !== void 0 && e.team_name !== null && e.team_name !== "" ? e.team_name : e.team_id === null ? "无团队" : hs(e.team_id) : e.team_id ?? "无团队";
}
function Yo(e) {
  return e.display_alias !== null && e.display_alias !== "" ? e.display_alias : dn(e.identity_card_id);
}
function Sr(e) {
  const t = e.display_alias !== null && e.display_alias !== "" ? `别名 ${e.display_alias}` : "无别名";
  return `Bot ${dn(e.identity_card_id)}（${t}）`;
}
function Vl(e, t = {}) {
  const n = document;
  if (typeof n.getElementById != "function" || n.getElementById(Mr) === null) {
    const x = n.createElement("style");
    x.setAttribute("id", Mr), x.textContent = Ul, (n.head ?? e).append(x);
  }
  const o = t.baseUrl ?? is, a = t.client ?? new cs({
    baseUrl: o,
    ...t.fetchImpl !== void 0 ? { fetchImpl: t.fetchImpl } : {},
    ...t.timeoutMs !== void 0 ? { timeoutMs: t.timeoutMs } : {},
    ...t.getToken !== void 0 ? { getToken: t.getToken } : {}
  }), r = ls(o) ?? "invalid-base-url", s = t.storage === void 0 ? Gl() : t.storage, l = t.requestFrame ?? ((x) => typeof globalThis.requestAnimationFrame == "function" ? globalThis.requestAnimationFrame(x) : setTimeout(() => x(Date.now()), 33)), u = t.cancelFrame ?? ((x) => {
    typeof globalThis.cancelAnimationFrame == "function" ? globalThis.cancelAnimationFrame(x) : clearTimeout(x);
  });
  let c = "loading", y = null, b = null, w = [], _ = ql(s, r), L = "", d = ml, B = "closed", A = null, D = "", P = 0, W = 0, X = !1, st = !1, j = !1, ut = !1, mt = 0, St = /* @__PURE__ */ new Map(), ft = [], gt = null, Rt = "", oe = io, Et = 0, Pt = null;
  const Nt = new AbortController(), Lt = T("canvas", {
    cls: "bc-canvas",
    attrs: { role: "img", "aria-label": "Bot 集群示意图，正在加载。使用右侧列表可聚焦或查看每个 Bot。" }
  }), Gt = T("div", { cls: "bc-overlay" }), Ce = T("div", { cls: "bc-hint", text: "拖动旋转 · 滚轮缩放 · 点击节点聚焦，再点一次进入详情 · Esc 退出" }), pe = T("div", { cls: "bc-stage" }, [Lt, Gt, Ce]), un = T("h2", { text: "Bot 集群" }), ze = T("span", { cls: "bc-tag", text: "只读" }), be = T("div", { cls: "bc-chips" }), Ae = T("button", { cls: "bc-btn", text: "刷新", attrs: { type: "button", "aria-label": "刷新 Bot 集群数据" } }), Z = T("header", { cls: "bc-top" }, [un, ze, be, Ae]), q = T("div", { cls: "bc-banner", attrs: { role: "status" } });
  ln(q, !0);
  const ae = T("button", { cls: "bc-btn", text: "▸", attrs: { type: "button", "aria-label": "收起侧栏", "aria-expanded": "true" } }), fn = T("strong", { text: "Bot 列表" }), tn = T("input", { cls: "bc-input", attrs: { type: "search", placeholder: "搜索 ID / 别名 / 团队", "aria-label": "搜索 Bot" } }), je = T("div", { cls: "bc-legend" }), z = T("button", { cls: "bc-btn", text: "全部显示", attrs: { type: "button" } }), Ee = T("div", { cls: "bc-notice", attrs: { role: "status" } });
  ln(Ee, !0);
  const en = T("ul", { cls: "bc-list", attrs: { "aria-label": "Bot 列表" } }), hn = T("div", { cls: "bc-side-body" }, [tn, je, z, Ee, en]), Ln = T("aside", { cls: "bc-side", attrs: { "aria-label": "Bot 筛选与列表" } }, [T("div", { cls: "bc-side-head" }, [ae, fn]), hn]), Bt = T("button", { cls: "bc-btn", text: "← 返回（Esc）", attrs: { type: "button" } }), Yt = T("h2"), tt = T("span", { cls: "bc-mono bc-tag" }), Vt = T("div", { cls: "bc-detail-body" }), Kt = T("section", { cls: "bc-detail", attrs: { "aria-label": "Bot 详情" } }, [T("div", { cls: "bc-detail-head" }, [Bt, Yt, tt]), Vt]);
  ln(Kt, !0);
  const re = T("div", { cls: "bc-body" }, [pe, Ln, Kt]);
  e.replaceChildren(T("section", { cls: "bc-root", attrs: { "aria-label": "Bot 集群面板（只读）", tabindex: "-1" } }, [Z, q, re]));
  const Dt = e.children[0];
  t.fill === !0 && Dt !== void 0 && (Dt.style.height = "100%", Dt.style.minHeight = "0");
  const zt = Tl(t.matchMedia === void 0 ? Yl() : t.matchMedia, () => {
    dt.setReduced(zt.reduced), yt();
  }), dt = new jl(Lt, zt.reduced);
  function se() {
    return j ? !1 : e.isConnected === !1 ? (mt += 1, ut || mt >= Xl ? (an(), !1) : !0) : (ut = !0, !0);
  }
  function Xe() {
    return b === null ? [] : b.bots.filter((x) => !_.has(x.identity_card_id));
  }
  function pn() {
    const x = Xe();
    ft = x.map((nt) => nt.identity_card_id);
    const C = It() ? pr(
      x.map((nt) => ({ key: nt.identity_card_id, team: nt.team_id, teamLabel: _r(nt, !0) })),
      { grouped: !0 }
    ) : pr(x.map((nt) => ({ key: nt.identity_card_id, team: nt.team_id }))), at = new Map(x.map((nt) => [nt.identity_card_id, nt])), Y = [];
    for (const nt of C.nodes) {
      const K = at.get(nt.key);
      K !== void 0 && Y.push({
        key: K.identity_card_id,
        alias: K.display_alias,
        layout: nt,
        color: St.get(K.team_id) ?? St.get(null),
        style: mr(K),
        util: Bl(K),
        badges: Nl(K)
      });
    }
    dt.setData(Y, C.arcs, C.levels, w.map((nt) => ({ from: nt.from, to: nt.to })), C.radius);
    const ie = b === null ? 0 : b.bots.length;
    Lt.setAttribute(
      "aria-label",
      `Bot 集群示意图：共 ${ie} 个 Bot，当前显示 ${Y.length} 个，按团队分色，每圈最多 12 个，超出向上叠成塔。每个节点标注身份卡 ID 与别名。点击节点聚焦，再点一次进入详情，Esc 退出。使用右侧列表可用键盘操作。`
    ), He({ type: "dataChanged", visibleKeys: new Set(ft) });
  }
  function Le() {
    const x = [];
    b !== null && b.truncated && x.push(`仅显示前 ${b.bots.length} 个（共 ${b.totalVisible} 个）`), b !== null && b.overClaim && x.push(`收到 ${b.receivedCount} 条，服务端自称 ${b.claimedTotal} 条，数据自相矛盾，仅供参考`), b !== null && b.pageCapped && x.push(`已读取 ${fa} 页上限，服务端仍有更多未读取`), b !== null && b.drift && x.push("分页期间服务端汇总发生变化，数据可能不一致"), b !== null && b.totalsMismatch && !b.overClaim && !b.drift && x.push(`汇总与列表不一致：服务端汇总 ${b.totals.bots} 个，可见 ${b.totalVisible} 个，汇总数字仅供参考`);
    const S = b?.degraded ?? [];
    S.length > 0 && x.push(`部分数据暂不可用（${S.join("、")}），相关字段显示为 —`), dt.lite && x.push("节点较多，已降级绘制（关闭流光与细节）"), q.textContent = x.join("；"), ln(q, x.length === 0);
  }
  function me(x) {
    Rt = x, Ee.textContent = x, ln(Ee, x === "");
  }
  function It() {
    return b !== null && b.gateway !== void 0;
  }
  function Ue() {
    if (b === null || b.gateway === void 0) return;
    const x = b.totals, S = b.gateway, C = [
      T("span", { cls: "bc-chip", text: `Bot ${x.bots}（显示 ${ft.length}）` }),
      T("span", { cls: "bc-chip", text: `团队 ${S.teams}` })
    ];
    x.active_runs !== null && C.push(T("span", { cls: "bc-chip", text: `在飞会话 ${x.active_runs}` })), S.keyTotal !== null && C.push(T("span", { cls: "bc-chip", text: `Key 总数 ${S.keyTotal}` })), S.memoryTotal !== null && C.push(T("span", { cls: "bc-chip", text: `记忆总数 ${S.memoryTotal}` })), S.keyUnbound !== null && S.keyUnbound > 0 && C.push(T("span", { cls: "bc-chip bc-chip--warn", text: `未归属 Key ${S.keyUnbound}` })), C.push(T("span", { cls: "bc-chip bc-mono", text: ma(b.generated_at) })), be.replaceChildren(...C), Le();
  }
  function nn() {
    if (It()) {
      Ue();
      return;
    }
    const x = [];
    if (b !== null) {
      const S = b.totals, C = b.totalsMismatch;
      x.push(T("span", { cls: C ? "bc-chip bc-chip--warn" : "bc-chip", text: `Bot ${S.bots}（显示 ${ft.length}${C ? "，汇总与列表不一致" : ""}）` })), x.push(T("span", { cls: "bc-chip", text: `活跃 Run ${_e(S.active_runs)}` })), x.push(T("span", { cls: (S.quarantined_slots ?? 0) > 0 ? "bc-chip bc-chip--warn" : "bc-chip", text: `隔离槽位 ${_e(S.quarantined_slots)}` })), x.push(T("span", { cls: (S.unknown_effects ?? 0) > 0 ? "bc-chip bc-chip--warn" : "bc-chip", text: `未决 effect ${_e(S.unknown_effects)}` })), b.limits.configured || x.push(T("span", { cls: "bc-chip bc-chip--warn", text: "全局限额未配置" })), x.push(T("span", { cls: "bc-chip bc-mono", text: ma(b.generated_at) }));
    }
    be.replaceChildren(...x), Le();
  }
  function Ct() {
    if (Gt.replaceChildren(), c === "loading")
      Gt.append(T("div", { cls: "bc-msg", attrs: { role: "status" } }, [T("p", { text: "正在加载 Bot 集群…" })]));
    else if (c === "error") {
      const x = T("button", { cls: "bc-btn", text: "重试", attrs: { type: "button" } });
      x.addEventListener("click", () => {
        jt();
      }), Gt.append(T("div", { cls: "bc-msg", attrs: { role: "alert" } }, [T("p", { text: "加载失败" }), T("p", { cls: "bc-sub", text: y ?? "未知错误" }), x]));
    } else if (b !== null && b.bots.length === 0)
      Gt.append(T("div", { cls: "bc-msg", attrs: { role: "status" } }, [T("p", { text: "暂无 Bot" }), T("p", { cls: "bc-sub", text: "当前身份可见范围内没有 Bot。" })]));
    else if (b !== null && ft.length === 0) {
      const x = T("button", { cls: "bc-btn", text: "全部显示", attrs: { type: "button" } });
      x.addEventListener("click", qe), Gt.append(T("div", { cls: "bc-msg", attrs: { role: "status" } }, [T("p", { text: "所有 Bot 都已被隐藏" }), x]));
    }
  }
  function $n(x) {
    if (L === "") return !0;
    const S = L.toLowerCase();
    return x.identity_card_id.toLowerCase().includes(S) || (x.display_alias ?? "").toLowerCase().includes(S) || (x.team_id ?? "").toLowerCase().includes(S);
  }
  function ge() {
    const x = b === null ? [] : b.bots, S = /* @__PURE__ */ new Map();
    for (const K of x) S.set(K.team_id, (S.get(K.team_id) ?? 0) + 1);
    const C = /* @__PURE__ */ new Map();
    for (const K of x) C.has(K.team_id) || C.set(K.team_id, _r(K, It()));
    const at = [];
    for (const [K, Ot] of [...S.entries()].sort((Ut, V) => (Ut[0] ?? "￿") < (V[0] ?? "￿") ? -1 : 1).slice(0, 40)) {
      const Ut = St.get(K), V = T("span", { cls: "bc-sw" });
      Ut !== void 0 && (V.style.background = pt(Ut, 1, 0.9)), at.push(T("span", {}, [V, `${C.get(K) ?? K ?? "无团队"} ${Ot}`]));
    }
    je.replaceChildren(...at);
    const Y = x.filter($n), ie = Y.slice(0, oe);
    Et = ie.length;
    const nt = [];
    for (const K of ie) {
      const Ot = K.identity_card_id, Ut = _.has(Ot), V = T("input", { attrs: { type: "checkbox", "aria-label": `显示 ${Sr(K)}` } });
      V.checked = !Ut, V.addEventListener("change", () => ve(Ot, !V.checked));
      const rn = St.get(K.team_id), Tt = T("span", { cls: "bc-sw" });
      rn !== void 0 && (Tt.style.background = pt(rn, 1, 0.9));
      const Ve = mr(K).label, Nn = It() ? "" : [(K.quarantined_slots ?? 0) > 0 ? `隔离 ${K.quarantined_slots}` : "", (K.unknown_effects ?? 0) > 0 ? `未决 ${K.unknown_effects}` : ""].filter((Ge) => Ge !== "").join(" · "), Bn = T(
        "button",
        { cls: "bc-rowbtn", attrs: { type: "button", "aria-label": `聚焦 ${Sr(K)}`, "aria-pressed": d.focus === Ot ? "true" : "false" } },
        [
          T("span", { cls: "bc-alias" }, [Tt, Yo(K)]),
          T("span", { cls: "bc-sub bc-mono", text: `${dn(Ot)} · ${Ve}${Nn === "" ? "" : ` · ${Nn}`}` })
        ]
      );
      Bn.addEventListener("click", () => {
        Ut || He({ type: "nodeClick", key: Ot });
      }), nt.push(T("li", { cls: Ut ? "bc-row bc-row--hidden" : "bc-row" }, [V, Bn]));
    }
    if (Y.length > ie.length) {
      const K = T("button", { cls: "bc-btn bc-more", text: `显示更多（已显示 ${ie.length} / ${Y.length}）`, attrs: { type: "button" } });
      K.addEventListener("click", () => {
        j || (oe += io, ge());
      }), nt.push(T("li", { cls: "bc-row" }, [K]));
    }
    en.replaceChildren(...nt);
  }
  function Rn(x, S) {
    return [T("dt", { text: x }), T("dd", { text: S })];
  }
  function on() {
    if (B === "closed") {
      ln(Kt, !0);
      return;
    }
    ln(Kt, !1);
    const x = d.detail ?? "", S = b?.bots.find((V) => V.identity_card_id === x);
    if (Yt.textContent = S !== void 0 ? Yo(S) : dn(x), tt.textContent = dn(x), Vt.replaceChildren(), B === "loading") {
      Vt.append(T("p", { text: "正在加载详情…", attrs: { role: "status" } }));
      return;
    }
    if (B === "error" || A === null) {
      const V = T("button", { cls: "bc-btn", text: "重试", attrs: { type: "button" } });
      V.addEventListener("click", () => {
        ye(x);
      }), Vt.append(T("p", { text: D, attrs: { role: "alert" } }), V);
      return;
    }
    const C = A;
    Yt.textContent = Yo(C);
    const at = T("dl", { cls: "bc-dl" }), Y = C.gateway, ie = Y === void 0 ? [
      ["身份卡 ID", dn(C.identity_card_id)],
      ["别名（仅展示）", C.display_alias ?? "—"],
      ["团队", C.team_id ?? "—"],
      ["状态", In[C.state]],
      ["活跃 Run", `${_e(C.active_runs)} / ${_e(C.max_active_runs)}`],
      ["排队 Run", _e(C.pending_runs)],
      ["隔离槽位", _e(C.quarantined_slots)],
      ["未决 effect", _e(C.unknown_effects)],
      ["停止请求", C.stop_requested === null ? "—" : C.stop_requested ? "是" : "否"],
      ["最后心跳", C.last_heartbeat_at ?? "—"],
      ["最后活动", C.last_activity_at ?? "—"]
    ] : [
      ["身份卡 ID", dn(C.identity_card_id)],
      ["名称", Y.card_name ?? "—"],
      ["角色", Y.role ?? "—"],
      ["团队", Y.team_name ?? (C.team_id === null ? "—" : hs(C.team_id))],
      ["队长", Y.is_lead === null ? "—" : Y.is_lead ? "是" : "否"],
      ["状态", `${In[C.state]}（网关原值：${Y.raw_status ?? "—"}）`],
      ["启用中的 Key 数", _e(Y.key_count)],
      ["记忆数", _e(Y.memory_count)],
      ["在飞会话", _e(C.active_runs)],
      ["最近活动", Xo(C.last_activity_at)],
      ["最近心跳", Xo(C.last_heartbeat_at)]
    ];
    for (const [V, rn] of ie) at.append(...Rn(V, rn));
    const nt = Y === void 0 || Y.recent_available;
    if (Vt.append(at, T("h3", { text: Y === void 0 ? `最近 Run（${C.recent_runs.length}）` : `最近会话（${nt ? C.recent_runs.length : "—"}）` })), C.recent_runs.length === 0) {
      const V = Y === void 0 ? "暂无 Run 记录。" : nt ? "窗口内没有这张身份卡的工具调用记录（只说明窗口内无记录，不代表从未使用）。" : "最近会话暂不可用：实时数据源本次未返回，这不代表没有使用。";
      Vt.append(T("p", { cls: "bc-sub", text: V }));
      return;
    }
    const Ot = T("tr", {}, (Y === void 0 ? ["Run ID", "状态", "开始", "结束", "尝试状态"] : ["工具", "结果", "时间", "权限"]).map((V) => T("th", { text: V, attrs: { scope: "col" } }))), Ut = C.recent_runs.map(
      (V) => Y === void 0 ? T("tr", {}, [
        T("td", { cls: "bc-mono", text: V.run_id }),
        T("td", { text: V.state }),
        T("td", { cls: "bc-mono", text: V.started_at ?? "—" }),
        T("td", { cls: "bc-mono", text: V.ended_at ?? "—" }),
        T("td", { text: V.attempt_state ?? "—" })
      ]) : T("tr", {}, [
        T("td", { cls: "bc-mono", text: V.run_id }),
        T("td", { text: V.state }),
        T("td", { cls: "bc-mono", text: Xo(V.started_at) }),
        T("td", { text: V.attempt_state ?? "—" })
      ])
    );
    Vt.append(T("table", { cls: "bc-table" }, [T("thead", {}, [Ot]), T("tbody", {}, Ut)]));
  }
  function yt() {
    j || gt !== null || (gt = l((x) => {
      if (gt = null, j || !se()) return;
      B === "closed" && dt.frame(x);
      const S = n.visibilityState === "hidden";
      !zt.reduced && B === "closed" && !S && yt();
    }));
  }
  function Xt() {
    if (j) return;
    const x = pe.getBoundingClientRect(), S = x.width > 0 ? x.width : 800, C = x.height > 0 ? x.height : 520;
    dt.resize(S, C, globalThis.devicePixelRatio ?? 1), yt();
  }
  function He(x) {
    if (j) return;
    const S = gl(d, x);
    if (S === d) return;
    const C = d;
    d = S, dt.setFocus(S.focus), dt.pulse(0.8), S.detail !== C.detail && (S.detail !== null ? ye(S.detail) : $e()), ge(), yt();
  }
  async function ye(x) {
    const S = P += 1;
    B = "loading", A = null, on(), Bt.focus?.();
    let C;
    try {
      C = await a.getBot(x, Nt.signal);
    } catch {
      C = { ok: !1, failure: { kind: "network", status: 0, message: "加载详情时出现意外错误。" } };
    }
    j || S !== P || d.detail !== x || (C.ok ? (B = "ready", A = C.data) : (B = "error", D = C.failure.message), on());
  }
  function $e() {
    P += 1, B = "closed", A = null, on(), yt(), Dt?.focus?.();
  }
  function Ye(x) {
    if (j) return;
    _ = x;
    const S = Wl(s, r, _);
    me(S === "saved" ? "" : "无法保存隐藏设置（存储不可用），仅在本页有效。"), pn(), nn(), Ct(), ge(), yt();
  }
  function ve(x, S) {
    if (j) return;
    if (S && !_.has(x) && _.size >= vo) {
      me(`隐藏数量已达上限 ${vo}，未添加。请先在列表中重新显示一些 Bot。`), ge();
      return;
    }
    const C = new Set(_);
    S ? C.add(x) : C.delete(x), Ye(C);
  }
  function qe() {
    Ye(/* @__PURE__ */ new Set());
  }
  async function jt() {
    if (X || j) return;
    X = !0;
    const x = W += 1, S = It() && b !== null;
    S || (c = "loading", Ct()), Ae.setAttribute("disabled", "");
    let C, at;
    try {
      [C, at] = await Promise.all([a.listAllBots(Nt.signal), a.listLinks(Nt.signal)]);
    } catch {
      const Y = { kind: "network", status: 0, message: "加载过程中出现意外错误。" };
      C = { ok: !1, failure: Y }, at = { ok: !1, failure: Y };
    } finally {
      X = !1, j || Ae.removeAttribute("disabled");
    }
    if (!(j || x !== W)) {
      if (!C.ok && S) {
        me(`刷新失败：${C.failure.message}（仍显示上次数据）`), Ct();
        return;
      }
      C.ok ? (b = C.data, w = at.ok ? at.data : [], It() && me(""), c = "ready", y = null, St = Wo(b.bots.map((Y) => Y.team_id)), dt.pulse(1.2)) : (c = "error", y = C.failure.message, b = null, w = [], St = Wo([])), pn(), nn(), Ct(), ge(), yt();
    }
  }
  const Re = new bl();
  let We = 0, we = 0;
  function xe(x) {
    const S = Lt.getBoundingClientRect();
    return { x: x.clientX - S.left, y: x.clientY - S.top };
  }
  const $t = [];
  function Ft(x, S, C) {
    Lt.addEventListener(x, S, C), $t.push([x, S]);
  }
  Ft("pointerdown", (x) => {
    if (x.button !== 0 && x.button !== void 0) return;
    const S = xe(x);
    Re.down(S.x, S.y), We = S.x, we = S.y, Lt.setPointerCapture?.(x.pointerId);
  }), Ft("pointermove", (x) => {
    const S = xe(x);
    if (Re.isActive) {
      Re.move(S.x, S.y) && (dt.rotateBy(S.x - We, S.y - we), yt()), We = S.x, we = S.y;
      return;
    }
    const C = dt.hit(S.x, S.y);
    dt.setHover(C), Lt.className = C === null ? "bc-canvas" : "bc-canvas bc-canvas--hover", zt.reduced && yt();
  }), Ft("pointerup", (x) => {
    const S = xe(x), C = Re.up();
    if (Lt.releasePointerCapture?.(x.pointerId), C !== "click") return;
    const at = dt.hit(S.x, S.y);
    He(at === null ? { type: "blankClick" } : { type: "nodeClick", key: at });
  }), Ft("pointercancel", () => Re.cancel()), Ft("pointerleave", () => {
    dt.setHover(null), zt.reduced && yt();
  }), Ft(
    "wheel",
    (x) => {
      x.preventDefault(), dt.zoomBy(x.deltaY < 0 ? 1.1 : 1 / 1.1), yt();
    },
    { passive: !1 }
  );
  const Pe = (x) => {
    j || !se() || x.key === "Escape" && He({ type: "escape" });
  };
  n.addEventListener("keydown", Pe);
  const Pn = () => {
    se() && n.visibilityState !== "hidden" && yt();
  };
  n.addEventListener("visibilitychange", Pn), Ae.addEventListener("click", () => {
    jt();
  }), Bt.addEventListener("click", () => He({ type: "escape" })), z.addEventListener("click", qe), tn.addEventListener("input", () => {
    const x = () => {
      j || (L = tn.value.trim(), oe = io, ge());
    };
    Pt !== null && clearTimeout(Pt), Pt = null, (b?.bots.length ?? 0) > io ? Pt = setTimeout(x, Kl) : x();
  }), ae.addEventListener("click", () => {
    j || (st = !st, Ln.className = st ? "bc-side bc-side--collapsed" : "bc-side", ae.textContent = st ? "◂" : "▸", ae.setAttribute("aria-label", st ? "展开侧栏" : "收起侧栏"), ae.setAttribute("aria-expanded", st ? "false" : "true"), Xt());
  });
  let bn = null;
  typeof globalThis.ResizeObserver == "function" && (bn = new globalThis.ResizeObserver(() => Xt()), bn.observe(pe));
  function an() {
    if (!j) {
      j = !0, Nt.abort(), gt !== null && u(gt), gt = null, Pt !== null && clearTimeout(Pt), Pt = null, zt.dispose(), bn?.disconnect(), n.removeEventListener("keydown", Pe), n.removeEventListener("visibilitychange", Pn);
      for (const [x, S] of $t) Lt.removeEventListener(x, S);
      $t.length = 0, e.replaceChildren();
    }
  }
  return St = Wo([]), se(), Xt(), Ct(), ge(), nn(), t.autoLoad !== !1 && jt(), {
    refresh: jt,
    destroy: an,
    snapshot: () => ({
      phase: c,
      error: y,
      botKeys: b === null ? [] : b.bots.map((x) => x.identity_card_id),
      visibleKeys: [...ft],
      hiddenKeys: [..._],
      focus: d.focus,
      detail: d.detail,
      detailStatus: B,
      reducedMotion: zt.reduced,
      destroyed: j,
      lite: dt.lite,
      truncated: b?.truncated ?? !1,
      totalVisible: b?.totalVisible ?? 0,
      totalsMismatch: b?.totalsMismatch ?? !1,
      banner: q.textContent,
      notice: Rt,
      renderedRows: Et
    }),
    nodePosition: (x) => {
      const S = dt.positions().find((C) => C.key === x);
      return S === void 0 ? null : { x: S.x, y: S.y };
    }
  };
}
const Tr = "bo-style", Jl = `
.bo-root{position:absolute;inset:0;overflow:hidden;background:#14181f;color:#f4ece0;font:12px/1.45 "JetBrains Mono","Noto Sans SC","PingFang SC","Microsoft YaHei",monospace;-webkit-font-smoothing:antialiased}
.bo-root *{box-sizing:border-box}
.bo-canvas{position:absolute;image-rendering:pixelated;cursor:grab;touch-action:none;background:#14181f}
.bo-canvas.bo-drag{cursor:grabbing}
.bo-over{position:absolute;pointer-events:none;image-rendering:pixelated;z-index:1}
.bo-canvas.bo-pick{cursor:pointer}
.bo-sign{position:absolute;pointer-events:none;padding:0 6px;font:11px/14px "JetBrains Mono","Noto Sans SC",monospace;color:#fff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;text-shadow:0 1px 0 rgba(0,0,0,.6)}
.bo-sign b{color:#ffe3a3;font-weight:700}
.bo-plate{position:absolute;pointer-events:none;display:flex;flex-direction:column;justify-content:center;gap:1px;padding:2px 7px;background:linear-gradient(180deg,#3d2e20,#2b2019);border:2px solid #b8924f;box-shadow:inset 0 -2px 0 #6b512f,0 1px 0 rgba(0,0,0,.4);color:#f4ece0;overflow:hidden;text-shadow:0 1px 0 #000}
.bo-plate-n{font:700 12px/14px "Noto Sans SC","PingFang SC",sans-serif;color:#ffe3a3;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;word-break:break-all}
.bo-plate-s{font:10px/12px "JetBrains Mono","Noto Sans SC",monospace;color:#e6d3a8;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bo-top{position:absolute;left:0;right:0;top:0;height:56px;display:flex;align-items:center;gap:10px;padding:0 152px 0 12px;background:rgba(12,15,20,.94);border-bottom:1px solid rgba(255,226,186,.14);z-index:3}
.bo-brand{display:flex;flex-direction:column;min-width:0;margin-right:6px}
.bo-brand b{font:700 15px/1.1 "Noto Sans SC","PingFang SC",sans-serif;color:#ffe3a3;letter-spacing:.04em;white-space:nowrap}
.bo-brand small{font-size:9.5px;letter-spacing:.14em;color:#8a8170;white-space:nowrap}
.bo-chips{display:flex;gap:6px;flex-wrap:wrap;min-width:0}
.bo-chip{display:flex;gap:5px;align-items:baseline;padding:4px 8px;border:1px solid rgba(255,226,186,.18);background:rgba(20,24,31,.8);white-space:nowrap;font-size:10.5px;color:#a79d8c}
.bo-chip b{color:#f4ece0;font-weight:700;font-variant-numeric:tabular-nums}
.bo-chip.bo-ai b{color:#6fdcff}
.bo-chip.bo-hi b{color:#ffc46b}
.bo-spacer{flex:1}
.bo-modes{display:flex;gap:4px}
.bo-btn{font:500 11px/1 "JetBrains Mono","Noto Sans SC",monospace;color:#c4b9a6;background:rgba(20,24,31,.9);border:1px solid rgba(255,226,186,.22);padding:7px 10px;cursor:pointer;white-space:nowrap}
.bo-btn:hover{border-color:#ffc46b;color:#f4ece0}
.bo-btn:focus-visible{outline:1px solid #ffc46b;outline-offset:2px}
.bo-btn[aria-pressed="true"]{border-color:#ffc46b;color:#ffe3a3;box-shadow:inset 0 -2px 0 #ffc46b}
.bo-btn:disabled{opacity:.45;cursor:not-allowed;border-color:rgba(255,226,186,.12)}
.bo-btn:disabled:hover{color:#c4b9a6;border-color:rgba(255,226,186,.12)}
.bo-clock{font-variant-numeric:tabular-nums;color:#f4ece0;font-size:12px;min-width:64px;text-align:right}
.bo-left,.bo-right{position:absolute;top:56px;bottom:132px;width:220px;overflow:auto;padding:12px;background:#0e1117;border-right:1px solid rgba(255,226,186,.12);z-index:2}
.bo-right{left:auto;right:0;width:260px;border-right:0;border-left:1px solid rgba(255,226,186,.12)}
.bo-narrow .bo-left,.bo-narrow .bo-right{display:none}
.bo-h{font:700 11px/1.2 "Noto Sans SC","PingFang SC",sans-serif;color:#ffe3a3;letter-spacing:.08em;margin:0 0 8px;display:flex;justify-content:space-between;align-items:baseline}
.bo-h em{font-style:normal;font-size:9.5px;color:#7d7163;letter-spacing:.12em;font-weight:400}
.bo-metric{display:flex;justify-content:space-between;align-items:baseline;padding:6px 0;border-bottom:1px solid rgba(255,226,186,.08)}
.bo-metric span{color:#a79d8c}
.bo-metric b{font-size:16px;color:#f4ece0;font-variant-numeric:tabular-nums}
.bo-metric b.bo-ai{color:#6fdcff}
.bo-note{margin-top:10px;font-size:10.5px;color:#8a8170;line-height:1.5}
.bo-note.bo-warn{color:#ffb340}
.bo-events{list-style:none;margin:0;padding:0}
.bo-events li{display:grid;grid-template-columns:58px 1fr;gap:2px 6px;padding:5px 0;border-bottom:1px solid rgba(255,226,186,.07);font-size:10.5px}
.bo-events .bo-t{color:#7d7163;font-variant-numeric:tabular-nums}
.bo-events .bo-n{color:#f4ece0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bo-events .bo-x{color:#a79d8c;grid-column:2;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bo-events .bo-ok{color:#5fe3a1}
.bo-events .bo-bad{color:#ff5a4f}
.bo-bottom{position:absolute;left:0;right:0;bottom:0;height:132px;display:flex;gap:8px;padding:10px 12px;overflow-x:auto;overflow-y:hidden;background:rgba(12,15,20,.96);border-top:1px solid rgba(255,226,186,.14);z-index:3}
.bo-card{flex:0 0 200px;padding:8px 10px;border:1px solid rgba(255,226,186,.16);background:rgba(20,24,31,.9);cursor:pointer;text-align:left;color:inherit;font:inherit;display:flex;flex-direction:column;gap:3px;min-width:0}
.bo-card:hover,.bo-card:focus-visible{border-color:#ffc46b;outline:none}
.bo-card.bo-sel{border-color:#ffc46b;box-shadow:inset 0 -2px 0 #ffc46b}
.bo-card-h{display:flex;justify-content:space-between;gap:6px;align-items:baseline;min-width:0}
.bo-card-h b{font:700 12.5px/1.2 "Noto Sans SC","PingFang SC",sans-serif;color:#f4ece0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bo-card-h span{font-size:10px;color:#8a8170;white-space:nowrap}
.bo-card-s{font-size:10.5px;color:#a79d8c;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bo-card-s b{color:#f4ece0;font-weight:500;font-variant-numeric:tabular-nums}
.bo-people{position:absolute;overflow:auto;padding:12px 16px;background:rgba(14,17,23,.97);z-index:2;display:none}
.bo-people.bo-on{display:block}
.bo-row{display:grid;grid-template-columns:minmax(120px,1.4fr) minmax(90px,1fr) 80px 60px 110px;gap:8px;align-items:center;width:100%;padding:7px 8px;border:0;border-bottom:1px solid rgba(255,226,186,.08);background:transparent;color:inherit;font:inherit;text-align:left;cursor:pointer}
.bo-row:hover{background:rgba(255,226,186,.05)}
.bo-row.bo-head{cursor:default;color:#7d7163;font-size:10px;letter-spacing:.1em}
.bo-row span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bo-dot{display:inline-block;width:7px;height:7px;margin-right:6px;vertical-align:1px}
.bo-status{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);max-width:70%;padding:12px 16px;background:rgba(12,15,20,.92);border:1px solid rgba(255,226,186,.2);text-align:center;color:#f4ece0;z-index:4;display:none}
.bo-status.bo-on{display:block}
.bo-banner{position:absolute;left:50%;transform:translateX(-50%);top:64px;padding:5px 10px;background:rgba(40,28,12,.92);border:1px solid #ffb340;color:#ffd08a;font-size:11px;z-index:4;display:none;white-space:nowrap}
.bo-banner.bo-on{display:block}
.bo-detail{position:absolute;right:276px;top:68px;width:300px;max-height:calc(100% - 210px);overflow:auto;padding:12px;background:rgba(12,15,20,.97);border:1px solid rgba(255,226,186,.22);z-index:5;display:none}
.bo-detail.bo-on{display:block}
.bo-narrow .bo-detail{right:12px}
.bo-detail h3{margin:0 0 6px;font:700 14px/1.3 "Noto Sans SC","PingFang SC",sans-serif;color:#ffe3a3}
.bo-kv{display:grid;grid-template-columns:86px 1fr;gap:4px 8px;font-size:11px}
.bo-kv dt{color:#8a8170}
.bo-kv dd{margin:0;color:#f4ece0;word-break:break-all;font-variant-numeric:tabular-nums}
.bo-calls{margin:8px 0 0;padding:0;list-style:none;font-size:10.5px}
.bo-calls li{display:flex;justify-content:space-between;gap:6px;padding:3px 0;border-bottom:1px solid rgba(255,226,186,.07)}
.bo-calls li span:first-child{color:#8a8170}
.bo-readonly{margin-top:10px;font-size:10px;color:#7d7163}
.bo-lbl{font-size:10px;color:#7d7163}
.bo-form{display:grid;gap:6px;margin:10px 0 0;padding-top:8px;border-top:1px solid rgba(160,176,196,.16)}
.bo-field{display:grid;gap:3px;font-size:10.5px;color:#9fb0c4}
.bo-inp{width:100%;box-sizing:border-box;background:#18202a;color:#e6edf5;border:1px solid #3a4656;border-radius:3px;padding:5px 7px;font:11.5px/1.4 "Noto Sans SC",sans-serif;resize:vertical}
.bo-inp:focus{outline:1px solid #7f93a7}
.bo-task{display:grid;gap:3px;padding:6px 0;border-bottom:1px solid rgba(160,176,196,.12);font-size:11.5px;color:#e6edf5}
.bo-task b{font-weight:600;font-size:10.5px;color:#9fb0c4}
.bo-task small{color:#9fb0c4;word-break:break-all}
.bo-acts{display:flex;gap:6px;flex-wrap:wrap;margin-top:2px}
.bo-acts .bo-btn{padding:2px 8px}
.bo-form .bo-btn{justify-self:start}
.bo-sep{display:inline-block;width:1px;height:20px;margin:0 4px;background:rgba(160,176,196,.3);vertical-align:middle}
.bo-board{position:absolute;top:56px;left:0;right:0;bottom:0;display:none;flex-direction:column;gap:10px;padding:12px 16px;overflow:auto;background:linear-gradient(180deg,#121821,#0e131b);z-index:3;color:#dbe4ef}
.bo-board.bo-on{display:flex}
.bo-bhead{display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:10px 12px;background:rgba(40,52,68,.45);backdrop-filter:blur(8px);border:1px solid rgba(143,163,186,.22);border-radius:10px}
.bo-btitle{font-size:14px;color:#eaf1f8;letter-spacing:.04em}
.bo-primary{border-color:#8fa9c8!important;color:#eaf1f8!important}
.bo-cols{display:grid;grid-template-columns:repeat(6,minmax(150px,1fr));gap:10px;min-height:260px}
.bo-col{display:flex;flex-direction:column;gap:8px;padding:8px;min-height:240px;background:rgba(36,46,60,.5);backdrop-filter:blur(6px);border:1px solid rgba(143,163,186,.18);border-radius:10px}
.bo-col.bo-over{border-color:#9dbbe0;box-shadow:0 0 0 1px rgba(157,187,224,.4) inset}
.bo-colh{display:flex;justify-content:space-between;align-items:center;padding:2px 4px;color:#c7d5e4}
.bo-badge{min-width:20px;padding:1px 7px;border-radius:999px;text-align:center;background:rgba(143,169,200,.22);color:#eaf1f8;font-size:11px}
.bo-kcard{position:relative;display:flex;gap:0;background:rgba(22,30,42,.85);border:1px solid rgba(143,163,186,.2);border-radius:8px;cursor:grab;touch-action:none;user-select:none;overflow:hidden}
.bo-kcard.bo-sel{border-color:#9dbbe0;box-shadow:0 0 0 1px rgba(157,187,224,.35)}
.bo-kcard.bo-kdrag{opacity:.35}
.bo-ghost{position:fixed;pointer-events:none;z-index:20;opacity:.92;box-shadow:0 8px 22px rgba(0,0,0,.45);transform:rotate(-1deg)}
.bo-strip{width:4px;flex:0 0 4px}
.bo-p-high{background:#e0655a}
.bo-p-normal{background:#7f9fc4}
.bo-p-low{background:#5f6b7a}
.bo-kbody{flex:1;min-width:0;padding:7px 8px;display:flex;flex-direction:column;gap:5px}
.bo-kbody b{font-size:12px;color:#eaf1f8;font-weight:600;word-break:break-all}
.bo-krow{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.bo-kbody small{color:#9fb1c6;font-size:11px}
.bo-chip{padding:0 6px;border-radius:4px;background:rgba(143,169,200,.16);color:#c7d5e4;font-size:10.5px}
.bo-due{background:rgba(224,178,90,.16);color:#f0cf8a}
.bo-avatar{display:inline-flex;align-items:center;justify-content:center;width:28px;height:36px;background:rgba(14,19,27,.8);border-radius:4px;overflow:hidden}
.bo-avatar-px{width:24px;height:36px;image-rendering:pixelated}
.bo-avatar-none{width:28px;height:28px;border:1px dashed #8fa3ba;border-radius:50%;color:#9fb1c6;font-size:11px;line-height:26px;text-align:center}
.bo-side{position:absolute;top:56px;right:0;bottom:0;width:360px;max-width:92%;display:none;flex-direction:column;gap:8px;padding:14px;overflow:auto;background:rgba(24,32,44,.94);backdrop-filter:blur(10px);border-left:1px solid rgba(143,163,186,.24);z-index:6;transform:translateX(100%);transition:transform .22s ease}
.bo-side.bo-on{display:flex;transform:none}
.bo-shead{display:flex;justify-content:space-between;align-items:center;gap:8px;color:#eaf1f8}
.bo-close{padding:0 8px}
.bo-smeta{display:flex;flex-direction:column;gap:4px}
.bo-slist{display:flex;flex-direction:column;gap:4px;padding-top:6px;border-top:1px solid rgba(143,163,186,.18)}
.bo-modal{position:absolute;inset:0;display:none;align-items:center;justify-content:center;background:rgba(8,11,16,.6);z-index:8}
.bo-modal.bo-on{display:flex}
.bo-dialog{width:min(420px,92%);display:flex;flex-direction:column;gap:8px;padding:16px;background:rgba(28,37,50,.97);border:1px solid rgba(143,163,186,.28);border-radius:12px;box-shadow:0 14px 40px rgba(0,0,0,.5)}
@media (prefers-reduced-motion: reduce){.bo-canvas{animation:none}}
.bo-pbar{display:flex;flex-direction:column;gap:6px}
.bo-ptabs{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.bo-ptab{display:inline-flex;gap:6px;align-items:baseline;font:500 11px/1.2 "Noto Sans SC","PingFang SC",sans-serif;color:#c7d5e4;background:rgba(36,46,60,.6);border:1px solid rgba(143,163,186,.22);border-radius:999px;padding:4px 10px;cursor:pointer;white-space:nowrap}
.bo-ptab b{font-weight:600;font-variant-numeric:tabular-nums;color:#eaf1f8}
.bo-ptab:hover{border-color:#9dbbe0}
.bo-ptab[aria-pressed="true"]{border-color:#9dbbe0;background:rgba(157,187,224,.18);color:#eaf1f8}
.bo-ptab:disabled{opacity:.45;cursor:not-allowed}
.bo-ptab-more{padding:4px 8px;color:#9fb1c6}
.bo-pmenu{display:flex;flex-wrap:wrap;gap:6px;align-items:center;padding:8px 10px;background:rgba(28,37,50,.9);border:1px solid rgba(143,163,186,.2);border-radius:8px}
.bo-pmenu .bo-inp{flex:1 1 160px;width:auto}
.bo-pform{display:flex;flex-direction:column;gap:8px;padding:10px;background:rgba(28,37,50,.9);border:1px solid rgba(143,163,186,.2);border-radius:8px}
.bo-checks{display:flex;flex-wrap:wrap;gap:6px 10px}
.bo-check{display:inline-flex;gap:4px;align-items:center;font-size:11px;color:#c7d5e4;cursor:pointer}
.bo-unclaimed{background:rgba(240,207,138,.18);color:#f0cf8a}
.bo-chat{display:flex;flex-direction:column;gap:6px;max-height:280px;overflow-y:auto;padding:6px;background:rgba(14,19,27,.7);border:1px solid rgba(143,163,186,.16);border-radius:8px}
.bo-msg{display:grid;gap:3px;padding:6px 8px 6px 10px;background:rgba(36,46,60,.45);border-left:3px solid #7f9fc4;border-radius:4px}
.bo-msg-h{display:flex;gap:6px;align-items:center;flex-wrap:wrap;font-size:10.5px;color:#9fb1c6}
.bo-msg-h b{color:#eaf1f8;font-weight:600}
.bo-msg-t{font-size:11.5px;color:#e6edf5;white-space:pre-wrap;word-break:break-word}
.bo-msg-at{color:#9dbbe0;font-size:10.5px}
.bo-tag{padding:0 6px;border-radius:4px;font-size:10px;line-height:16px;color:#0e131b;background:#7f9fc4}
.bo-tone-report{border-left-color:#e0b25a}
.bo-tone-review{border-left-color:#9dbbe0}
.bo-tone-reply{border-left-color:#5fd3b0}
.bo-tone-comment{border-left-color:#7f9fc4}
.bo-tone-system{border-left-color:#5f6b7a;background:rgba(36,46,60,.25)}
.bo-tag-report{background:#e0b25a}
.bo-tag-review{background:#9dbbe0}
.bo-tag-reply{background:#5fd3b0}
.bo-tag-comment{background:#7f9fc4}
.bo-tag-system{background:#5f6b7a;color:#eaf1f8}
.bo-composer{position:relative;display:grid;grid-template-columns:1fr auto;gap:6px;align-items:end}
.bo-compose-in{resize:none;min-width:0}
.bo-mention{position:absolute;left:0;bottom:100%;margin-bottom:4px;display:none;flex-direction:column;min-width:140px;max-height:200px;overflow-y:auto;background:rgba(20,27,38,.98);border:1px solid rgba(143,163,186,.3);border-radius:6px;padding:4px;z-index:2}
.bo-mention.bo-on{display:flex}
.bo-mention-item{text-align:left;font:12px/1.4 "Noto Sans SC",sans-serif;color:#dbe4ef;background:transparent;border:0;border-radius:4px;padding:4px 8px;cursor:pointer}
.bo-mention-item.bo-on,.bo-mention-item:hover{background:rgba(157,187,224,.2);color:#eaf1f8}
.bo-hist{font-size:11px;color:#9fb1c6}
.bo-hist summary{cursor:pointer;color:#c7d5e4}
.bo-hist small{display:block;padding:2px 0;word-break:break-all}
.bo-compose-acts{display:grid;gap:4px;align-content:end}
.bo-att-strip{grid-column:1 / -1;display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.bo-att-strip[hidden]{display:none}
.bo-att-field{display:grid;gap:6px}
.bo-att-card{display:inline-flex;align-items:center;gap:6px;max-width:280px;padding:4px 6px 4px 8px;background:rgba(20,24,31,.9);border:1px solid rgba(255,226,186,.22);color:#e6edf5;font-size:11px}
.bo-att-card.bo-att-bad{border-color:rgba(255,120,120,.6);color:#f2b8b8}
.bo-att-n{max-width:160px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:500}
.bo-att-s{color:#9fb1c6;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:120px}
.bo-att-card.bo-att-bad .bo-att-s{color:#f2b8b8;white-space:normal;max-width:none}
.bo-att-act{font:inherit;font-size:11px;background:transparent;border:0;color:#c4b9a6;cursor:pointer;padding:0 3px}
.bo-att-act:hover{color:#f3d9a8}
.bo-att-note{width:100%;font-size:10.5px;color:#ffb340;white-space:pre-wrap}
.bo-att-pick{display:inline-flex}
.bo-att-btn{width:100%}
.bo-att-row{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}
.bo-att-img{display:inline-flex;flex-direction:column;gap:3px;max-width:200px;color:#c7d5e4;font-size:10.5px;text-decoration:none}
.bo-att-img img{display:block;max-width:200px;max-height:160px;border:1px solid rgba(255,226,186,.22)}
.bo-att-file{font:inherit;font-size:11px;background:rgba(20,24,31,.9);border:1px solid rgba(255,226,186,.22);color:#e6edf5;padding:4px 8px;cursor:pointer;max-width:260px;text-align:left;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bo-att-file:hover{border-color:rgba(157,187,224,.6)}
.bo-att-file:disabled{opacity:.5;cursor:default}
.bo-drop{outline:1px dashed rgba(157,187,224,.6);outline-offset:2px}
`, Zl = /* @__PURE__ */ new Set(["sofa", "bookshelf", "billiardTable", "longTable", "bookWall"]);
function Ql(e) {
  return Zl.has(e);
}
const fo = 2, Ir = 14, An = 8, ho = 14;
function ps(e, t, n) {
  return e.x < t.x + t.w + n && t.x < e.x + e.w + n && e.y < t.y + t.h + n && t.y < e.y + e.h + n;
}
function tc(e, t) {
  return t.x >= e.x && t.y >= e.y && t.x + t.w <= e.x + e.w && t.y + t.h <= e.y + e.h;
}
function ec(e, t, n) {
  const o = e.y + e.h, a = t.length === 0 ? e.y + 6 : Math.max(...t.map((l) => l.y + l.h)), r = { x: e.x, y: a, w: e.w, h: Ir }, s = {
    x: n.x - An,
    y: a,
    w: n.w + 2 * An,
    h: Math.max(0, o - a)
  };
  return { aisle: r, doorAisle: s, bandTop: a + Ir };
}
function te(e, t, n, o, a, r, s) {
  for (const [l, u] of s) {
    const c = { x: Math.round(l), y: Math.round(u), w: a, h: r };
    if (!tc(n, c) || t.some((b) => ps(c, b, fo))) continue;
    const y = { kind: o, x: c.x, y: c.y, w: a, h: r };
    return e.push(y), t.push(c), y;
  }
  return null;
}
function nc(e, t, n) {
  const o = ec(e, t, n), a = [], r = [...t, o.aisle, o.doorAisle], s = e.y + e.h, l = e.x, u = e.y, c = e.w, y = te(a, r, e, "sofa", 24, 11, [
    [l + 4, s - 11],
    [l + 4, o.bandTop + 2]
  ]);
  return y !== null && te(a, r, e, "coffeeTable", 12, 7, [[y.x + y.w + fo + 1, y.y + 2]]), te(a, r, e, "cooler", 8, 22, [
    [l + c - 12, s - 22],
    [l + c - 12, o.bandTop + 2]
  ]), te(a, r, e, "tv", 22, 18, [
    [n.x + n.w + An + fo, s - 18],
    [n.x - An - fo - 22, s - 18]
  ]), te(a, r, e, "bookshelf", 12, 24, [
    [l + 2, u + 2],
    [l + 4, s - 24]
  ]), te(a, r, e, "plant", 9, 14, [
    [l + c - 11, u + 2],
    [l + c - 11, s - 14]
  ]), a;
}
function oc(e, t, n) {
  const o = t.y + t.h, a = t.x, r = t.y, s = t.w, l = { x: n.x - An, y: r, w: n.w + 2 * An, h: Math.max(0, o - r) }, u = [], c = [l];
  if (e === "billiard")
    return te(u, c, t, "billiardTable", 40, 22, [
      [a + 6, r + 12],
      [a + s - 46, r + 12],
      [a + 6, r + Math.floor(t.h * 0.35)]
    ]), te(u, c, t, "cueRack", 14, 6, [
      [a + 4, o - 8],
      [a + s - 18, o - 8]
    ]), te(u, c, t, "bar", 26, 11, [
      [a + s - 30, o - 13],
      [a + 6, o - 13]
    ]), u;
  const y = te(u, c, t, "longTable", 56, 12, [
    [a + 6, r + Math.floor(t.h * 0.45)],
    [a + s - 62, r + Math.floor(t.h * 0.45)]
  ]);
  return te(u, c, t, "bookWall", 40, 22, [
    [a + s - 44, r + 2],
    [a + s - 44, o - 22],
    [a + 2, r + 2]
  ]), te(u, c, t, "whiteboard", 26, 14, [
    [a + 6, r + 2],
    [a + 6, o - 16]
  ]), y !== null && te(u, c, t, "lamp", 6, 7, [[y.x + y.w - 8, y.y - 6]]), u;
}
function ac(e, t, n) {
  if (t <= 0 || e === "") return "";
  if (n(e) <= t) return e;
  const o = Array.from(e);
  for (let a = o.length - 1; a > 0; a--) {
    const r = `${o.slice(0, a).join("")}…`;
    if (n(r) <= t) return r;
  }
  return "";
}
function rc(e, t, n, o, a = ho) {
  const r = ac(n, e.w - 16, o);
  if (r === "") return null;
  const s = o(r), l = Math.round(e.x + (e.w - s) / 2), u = e.y + e.h - a - 2, c = e.y + Math.floor(e.h / 2);
  for (let y = u; y >= c; y -= 2) {
    const b = { x: l, y, w: s, h: a };
    if (!t.some((w) => ps(b, w, 2)))
      return { text: r, x: l, y };
  }
  return null;
}
const Be = 12, fe = 14, Xn = 4, he = 36, Te = 36, En = 10, _t = 24, ee = 6, ne = 8, bs = 6, sc = 8;
function ms(e) {
  let t = 3;
  for (; 4 * t - 4 < e; ) t += 2;
  return t;
}
function ic(e) {
  const t = e - 1, n = [];
  for (let o = 0; o < t; o++) n.push({ row: 0, col: o });
  for (let o = 0; o < t; o++) n.push({ row: o, col: t });
  for (let o = t; o > 0; o--) n.push({ row: t, col: o });
  for (let o = t; o > 0; o--) n.push({ row: o, col: 0 });
  return n;
}
function gs(e, t = Xn) {
  return Math.max(1, Math.ceil(e / t));
}
function ys(e, t = Xn) {
  return {
    w: 2 * ee + 2 * sc + t * he,
    h: _t + bs + e * Te + ne + 6
  };
}
function Cr(e, t = { width: 0, height: 0 }, n = Xn) {
  const o = ms(e.length), a = e.reduce((j, ut) => Math.max(j, ut.cardIds.length), 0), r = gs(a, n), s = ys(r, n), l = o + ws(e.length, o), u = l > o ? 1 : 0, c = (o - 1) * fe + 2 * Be, y = (l - 1) * fe + 2 * Be, b = Math.max(s.w, Math.floor((t.width - c) / o)), w = Math.max(s.h, Math.floor((t.height - y) / l)), _ = o * b + (o - 1) * fe + 2 * Be, L = l * w + (l - 1) * fe + 2 * Be, d = ic(o), B = (j, ut, mt, St, ft) => {
    const gt = Be + mt.col * (b + fe), Rt = Be + (mt.row + u) * (w + fe), oe = gt + Math.floor((b - n * he) / 2), Et = ft.map((Ce, pe) => ({
      cardId: Ce,
      x: oe + pe % n * he,
      y: Rt + _t + bs + Math.floor(pe / n) * Te
    })), Pt = { x: gt, y: Rt, w: b, h: w }, Nt = { x: gt + ee, y: Rt + _t, w: b - 2 * ee, h: w - _t - ne }, Lt = { x: gt + Math.floor(b / 2) - 7, y: Rt + w - ne, w: 14, h: ne }, Gt = St === "team" ? nc(Nt, Et.map(vs), Lt) : oc(St, Nt, Lt);
    return { teamId: j, index: ut, row: mt.row, col: mt.col, kind: St, rect: Pt, floor: Nt, seats: Et, door: Lt, furniture: Gt };
  }, A = e.map((j, ut) => B(j.teamId, ut, d[ut] ?? { row: 0, col: 0 }, "team", j.cardIds)), D = d.slice(e.length, e.length + 2);
  for (const j of [{ row: -1, col: 0 }, { row: o, col: 0 }])
    D.length < 2 && D.push(j);
  const P = ["billiard", "study"].map(
    (j, ut) => B(`public:${j}`, e.length + ut, D[ut] ?? { row: o, col: ut }, j, [])
  ), W = o - 2, X = {
    x: Be + b + fe,
    y: Be + (1 + u) * (w + fe),
    w: W * b + (W - 1) * fe,
    h: W * w + (W - 1) * fe
  }, st = {
    x: X.x + ee,
    y: X.y + _t,
    w: X.w - 2 * ee,
    h: X.h - _t - ne
  };
  return { grid: o, width: _, height: L, rooms: A, publics: P, chief: X, chiefFloor: st, rows: r };
}
function vs(e) {
  return { x: e.x, y: e.y, w: he, h: Te };
}
function ws(e, t) {
  return 4 * t - 4 - e < 2 ? 2 : 0;
}
function lc(e, t, n) {
  const o = ms(e), a = ys(gs(t, n), n), r = o + ws(e, o);
  return {
    width: o * a.w + (o - 1) * fe + 2 * Be,
    height: r * a.h + (r - 1) * fe + 2 * Be
  };
}
function cc(e, t, n, o) {
  let a = Xn, r = Number.POSITIVE_INFINITY;
  for (let s = Xn; s <= 8; s++) {
    const l = lc(e, t, s), u = Math.max(l.width / Math.max(1, n), l.height / Math.max(1, o));
    u < r - 1e-9 && (r = u, a = s);
  }
  return a;
}
const po = 0.5;
function dc(e, t, n, o, a) {
  const r = Math.min(e / Math.max(1, n), t / Math.max(1, o)), s = Math.floor(r * 4) / 4;
  return Math.min(a, Math.max(po, s));
}
const uc = 40;
function fc(e) {
  return e !== null && e.trim() !== "" ? e : "未命名身份卡";
}
function hc(e) {
  return e === "成功" || e === "失败" ? e : "—";
}
function xs(e) {
  if (e === null) return 0;
  const t = Date.parse(e);
  return Number.isFinite(t) ? t : 0;
}
function Vo(e) {
  let t = 0;
  for (const n of e) {
    if (n === null) return null;
    t += n;
  }
  return t;
}
function pc(e) {
  let t = null, n = Number.NEGATIVE_INFINITY;
  for (const o of e) {
    if (o === null) continue;
    const a = xs(o);
    a > n && (n = a, t = o);
  }
  return t;
}
function bc(e, t) {
  const n = e.recent_runs.map((a) => ({
    at: a.started_at,
    tool: a.run_id,
    state: hc(a.state),
    permission: a.attempt_state
  })), o = e.gateway ?? null;
  return {
    cardId: e.identity_card_id,
    name: fc(e.display_alias),
    role: o?.role ?? null,
    state: e.state,
    rawStatus: o?.raw_status ?? null,
    isLead: o === null ? null : o.is_lead,
    active: e.active_runs,
    lastActivityAt: e.last_activity_at,
    lastRequestAt: o?.last_request_at ?? null,
    memoryCount: o?.memory_count ?? null,
    keyCount: o?.key_count ?? null,
    recentTool: n.length > 0 ? n[0]?.tool ?? null : null,
    recentRuns: n,
    recentAvailable: o === null ? !1 : o.recent_available,
    teamId: e.team_id ?? "",
    teamName: t
  };
}
function mc(e) {
  return [...e.filter((t) => t.isLead === !0), ...e.filter((t) => t.isLead !== !0)];
}
function gc(e) {
  const t = /* @__PURE__ */ new Map();
  for (const r of e.teams)
    t.has(r.id) || t.set(r.id, { name: r.name, seats: [] });
  const n = [];
  for (const r of e.bots) {
    const s = r.team_id ?? "", l = t.get(s), u = l?.name ?? r.gateway?.team_name ?? r.team_name ?? null;
    l === void 0 && t.set(s, { name: u, seats: [] });
    const c = bc(r, u);
    n.push(c), t.get(s)?.seats.push(c);
  }
  const o = [];
  for (const [r, s] of t) {
    const l = mc(s.seats);
    o.push({
      teamId: r,
      name: s.name,
      seats: l,
      inFlight: Vo(l.map((u) => u.active)),
      memoryCount: Vo(l.map((u) => u.memoryCount)),
      keyCount: Vo(l.map((u) => u.keyCount)),
      lastActivityAt: pc(l.map((u) => u.lastActivityAt))
    });
  }
  const a = [];
  for (const r of n)
    for (const s of r.recentRuns)
      a.push({ at: s.at, atMs: xs(s.at), cardName: r.name, teamName: r.teamName, tool: s.tool ?? "工具调用", state: s.state });
  return a.sort((r, s) => s.atMs - r.atMs), {
    rooms: o,
    seats: n,
    events: a.slice(0, uc),
    totals: {
      bots: e.bots.length,
      teams: t.size,
      inFlight: e.activeRuns,
      memoryTotal: e.gateway?.memoryTotal ?? null,
      keyTotal: e.gateway?.keyTotal ?? null
    },
    degraded: e.degraded
  };
}
function Mt(e) {
  return e === null ? "—" : String(e);
}
const yc = /* @__PURE__ */ new Set(["Read", "Glob", "Grep", "ToolSearch"]), vc = /* @__PURE__ */ new Set(["Write", "Edit", "NotebookEdit"]), wc = /* @__PURE__ */ new Set(["WebFetch", "WebSearch"]);
function xc(e) {
  const n = { origin: e.origin === "ask" || e.origin === "room" || e.origin === "task" || e.origin === "chat" ? e.origin : null, asker: e.asker, tool: e.tool, saying: typeof e.saying == "string" ? e.saying : "" };
  if (e.failed) return { ...n, kind: "failed" };
  if (e.ended_ms_ago !== null) return { ...n, kind: "done" };
  if (e.state === "WAITING_APPROVAL") return { ...n, kind: "approval" };
  if (e.state === "STARTING") return { ...n, kind: "starting" };
  const o = e.tool;
  return o === null ? { ...n, kind: "think" } : o.endsWith("report_result") ? { ...n, kind: "report" } : o.includes("delegate") ? { ...n, kind: "delegate" } : yc.has(o) ? { ...n, kind: "read" } : vc.has(o) ? { ...n, kind: "write" } : o === "Bash" ? { ...n, kind: "cmd" } : wc.has(o) ? { ...n, kind: "web" } : { ...n, kind: "think" };
}
const Ar = {
  starting: "启动中",
  think: "思考中",
  read: "查资料",
  write: "写文件",
  cmd: "跑命令",
  web: "联网查",
  approval: "等审批",
  report: "交结果",
  delegate: "派任务",
  done: "完成",
  failed: "出错"
}, kc = { ask: "被询问", room: "群聊", task: "做任务", chat: "对话" };
function ks(e) {
  const t = e.origin === null ? "" : kc[e.origin];
  return t === "" ? Ar[e.kind] : `${t}·${Ar[e.kind]}`;
}
function Ms(e, t) {
  const n = t % 2 === 0;
  switch (e) {
    case "think":
    case "starting":
      return n ? "think0" : "think1";
    case "read":
    case "web":
      return n ? "read0" : "read1";
    case "approval":
      return n ? "hand0" : "hand1";
    case "report":
    case "done":
      return n ? "cheer0" : "cheer1";
    case "failed":
      return "sit1";
    default:
      return n ? "type0" : "type1";
  }
}
function Mc(e, t) {
  switch (e) {
    case "cmd":
      return t % 2 === 0 ? "#7dff9a" : "#3fbf66";
    case "web":
      return "#9ad1ff";
    case "approval":
      return t % 2 === 0 ? "#f2c14e" : "#7a5f1f";
    case "failed":
      return "#c9483f";
    case "done":
      return "#8fe0a0";
    case "write":
      return t % 2 === 0 ? "#f4ece0" : "#cfc6b6";
    default:
      return "#7fe3ff";
  }
}
const _c = {
  read: { rows: [".###...", "#+++#..", "#+++#..", "#+++#..", ".###...", "....##.", ".....##"], color: "#9ad1ff", accent: "#e6f4ff" },
  write: { rows: [".....##", "....###", "...###.", "..###..", ".###...", "+#.....", "++....."], color: "#f2c14e", accent: "#f4ece0" },
  cmd: { rows: ["#......", ".#.....", "..#....", ".#.....", "#..++++", ".......", "......."], color: "#7dff9a", accent: "#7dff9a" },
  web: { rows: ["..###..", ".#+#+#.", "#######", "#+.#.+#", "#######", ".#+#+#.", "..###.."], color: "#6fb7ff", accent: "#bfe0ff" },
  approval: { rows: ["...#...", "...#...", "...#...", "...#...", ".......", "...#...", "......."], color: "#f2c14e", accent: "#f2c14e" },
  report: { rows: ["#####..", "#+++#..", "#+++#.#", "#+++##.", "#+#.#..", "###+...", "......."], color: "#e8e1d4", accent: "#8fe0a0" },
  delegate: { rows: ["...#...", "....#..", "######.", "....#..", "...#...", "+++....", "+++...."], color: "#e0b25a", accent: "#f4ece0" },
  done: { rows: [".......", "......#", ".....#.", "#...#..", ".#.#...", "..#....", "......."], color: "#8fe0a0", accent: "#8fe0a0" },
  failed: { rows: ["#.....#", ".#...#.", "..#.#..", "...#...", "..#.#..", ".#...#.", "#.....#"], color: "#ff7a6b", accent: "#ff7a6b" }
}, Sc = { rows: ["..###..", ".#...#.", ".....#.", "...##..", "...#...", ".......", "...#..."], color: "#ffd98a", accent: "#ffd98a" };
function _s(e, t, n, o) {
  e(t + 1, n, 9, 11, "rgba(24,20,16,0.95)"), e(t, n + 1, 11, 9, "rgba(24,20,16,0.95)"), e(t + 1, n, 9, 1, o), e(t + 1, n + 10, 9, 1, o), e(t, n + 1, 1, 9, o), e(t + 10, n + 1, 1, 9, o), e(t + 5, n + 11, 1, 1, o);
}
function Ss(e, t, n, o) {
  o.rows.forEach((a, r) => {
    for (let s = 0; s < a.length; s++) {
      const l = a[s];
      l === "#" ? e(t + s, n + r, 1, 1, o.color) : l === "+" && e(t + s, n + r, 1, 1, o.accent);
    }
  });
}
function Tc(e, t, n, o, a) {
  const r = o === "approval" ? a % 2 === 0 ? "#f2c14e" : "#8a6a1e" : o === "failed" ? "#ff7a6b" : o === "done" ? "#8fe0a0" : "#e0b25a";
  if (_s(e, t, n, r), o === "think" || o === "starting") {
    const s = a % 4;
    for (let l = 0; l < 3; l++) e(t + 2 + l * 3, n + 5, 1, 1, l < s ? "#f4ece0" : "#6b5f4c");
    o === "starting" && e(t + 2, n + 8, Math.min(7, 1 + a % 7), 1, "#e0b25a");
    return;
  }
  Ss(e, t + 2, n + 2, _c[o]), o === "cmd" && a % 2 === 0 && e(t + 2 + 3, n + 2 + 4, 4, 1, "rgba(24,20,16,0.95)");
}
function Ic(e, t, n, o, a) {
  if (o === "done" || o === "failed") return;
  if (e(t, n, 11, 1, "#3a3126"), o === "approval") {
    a % 2 === 0 && e(t, n, 11, 1, "#f2c14e");
    return;
  }
  const r = a % 9;
  e(t + r, n, 3, 1, "#e0b25a");
}
const Wt = 16, Oe = 24, ga = 2, Er = [
  [210, 38, 46],
  [18, 52, 48],
  [150, 30, 40],
  [268, 28, 50],
  [42, 60, 52],
  [340, 36, 50],
  [190, 40, 42],
  [0, 0, 64],
  [95, 28, 44],
  [225, 22, 34],
  [28, 30, 38],
  [310, 22, 44]
], Cc = {
  hair: "#20303c",
  skin: "#f0c8a0",
  shirt: "#3f8f9b",
  pants: "#2c3a44",
  shoe: "#1c2228",
  eye: "#12181c",
  lead: !1,
  visitor: !0
}, Ac = ["#2b2118", "#5a3b22", "#1c1c24", "#8a5a2b", "#4a3426", "#6b4a2e"], Ec = ["#f3c9a0", "#e8b48a", "#d9a074", "#f6d6b4", "#c68a5e"], Lc = ["#3b3f4a", "#4a4236", "#2f3a46", "#55493c"], Lr = "#e0b25a";
function $c(e) {
  let t = 2166136261;
  for (let n = 0; n < e.length; n++)
    t ^= e.charCodeAt(n), t = Math.imul(t, 16777619) >>> 0;
  return t >>> 0;
}
function Ta(e, t, n) {
  const o = $c(e), a = (l, u) => l[(o >>> u) % l.length], r = Er[(o >>> 8) % Er.length], s = (o >>> 24) % 8;
  return {
    hair: a(Ac, 0),
    skin: a(Ec, 4),
    shirt: `hsl(${r[0]} ${r[1]}% ${r[2]}%)`,
    shirtDark: `hsl(${r[0]} ${r[1]}% ${Math.max(12, r[2] - 14)}%)`,
    shirtLight: `hsl(${r[0]} ${Math.max(0, r[1] - 8)}% ${Math.min(88, r[2] + 18)}%)`,
    outfit: n ? 2 : (o >>> 16) % 6,
    hairStyle: (o >>> 20) % 6,
    acc: s <= 3 ? s : 0,
    badge: `hsl(${t} 70% 58%)`,
    pants: a(Lc, 12),
    shoe: "#2a211b",
    eye: "#17130f",
    lead: n
  };
}
function Rc(e) {
  return { hair: "#6f6f74", skin: "#a9a9ad", shirt: "#5b5b61", pants: "#46464c", shoe: "#333", eye: "#222", lead: !1 };
}
function Pc(e, t, n) {
  const o = ga, a = (b, w, _, L, d) => {
    e.fillStyle = d, e.fillRect(b * o, w * o, _ * o, L * o);
  }, r = n.shirtDark ?? n.shirt, s = n.shirtLight ?? n.shirt, l = "rgba(0,0,0,0.16)", u = !(t === "stand" || t.startsWith("walk") || t.startsWith("talk")), c = t === "type1" || t === "cheer1" ? 1 : 0, y = t === "sit1";
  switch (a(5, c, 6, 1, n.hair), a(4, 1 + c, 8, 3, n.hair), a(4, 4 + c, 1, 3, n.hair), a(11, 4 + c, 1, 3, n.hair), a(5, 3 + c, 6, 6, n.skin), y ? (a(6, 6 + c, 1, 1, n.eye), a(9, 6 + c, 1, 1, n.eye)) : (a(6, 5 + c, 1, 2, n.eye), a(9, 5 + c, 1, 2, n.eye)), a(7, 8 + c, 2, 1, "#a4574a"), a(7, 9 + c, 2, 1, n.skin), y || (a(6, 5 + c, 0.5, 0.5, "#ffffff"), a(9, 5 + c, 0.5, 0.5, "#ffffff")), a(5, 7.5 + c, 1, 0.5, "rgba(214,110,96,0.45)"), a(10, 7.5 + c, 1, 0.5, "rgba(214,110,96,0.45)"), a(5, 4 + c, 6, 0.5, l), a(5.5, 1.5 + c, 3, 0.5, "rgba(255,255,255,0.2)"), n.hairStyle ?? 0) {
    case 1:
      a(4, 4 + c, 1, 6, n.hair), a(11, 4 + c, 1, 6, n.hair);
      break;
    case 2:
      a(12, 3 + c, 1.5, 5, n.hair), a(12.5, 8 + c, 1, 1, n.hair);
      break;
    case 3:
      a(5, 3 + c, 6, 1, n.hair), a(5, 4 + c, 1.5, 0.5, n.hair), a(9.5, 4 + c, 1.5, 0.5, n.hair);
      break;
    case 4:
      a(4, c, 8, 3, r), a(4, 3 + c, 9.5, 1, n.shirt), a(7, 1 + c, 2, 1, s);
      break;
    case 5:
      a(8, 1 + c, 0.5, 2.5, l), a(4, 3 + c, 3, 1, n.hair);
      break;
  }
  switch (n.acc === 1 ? (a(5.5, 4.5 + c, 5, 0.5, "#1b1b1f"), a(5.5, 7 + c, 2, 0.5, "#1b1b1f"), a(8.5, 7 + c, 2, 0.5, "#1b1b1f"), a(5.5, 4.5 + c, 0.5, 3, "#1b1b1f"), a(10, 4.5 + c, 0.5, 3, "#1b1b1f"), a(7.5, 4.5 + c, 1, 1, "#1b1b1f")) : n.acc === 2 ? (a(4, c, 8, 0.5, "#30343c"), a(3.5, 3 + c, 1, 4, "#30343c"), a(11.5, 3 + c, 1, 4, "#30343c"), a(3.5, 4 + c, 0.5, 2, "#7fe3ff")) : n.acc === 3 && (a(5.5, 7.5 + c, 5, 1.5, n.hair), a(7, 8 + c, 2, 0.5, "#a4574a")), a(3, 10 + c, 10, 8, n.shirt), n.outfit ?? 0) {
    case 1:
      a(4.5, 9.5 + c, 7, 1, r), a(5, 15 + c, 6, 2.5, r), a(6.5, 11 + c, 0.5, 2.5, "#efe9df"), a(9, 11 + c, 0.5, 2.5, "#efe9df");
      break;
    case 2:
      a(6, 10 + c, 4, 8, "#f2ece2"), a(5, 10 + c, 1.5, 5, r), a(9.5, 10 + c, 1.5, 5, r), a(7.75, 15 + c, 0.5, 0.5, r);
      break;
    case 3:
      a(3, 10 + c, 10, 8, "#e9e4da"), a(4.5, 10.5 + c, 7, 7.5, n.shirt), a(7, 10.5 + c, 2, 2, "#e9e4da"), a(4.5, 17 + c, 7, 1, r);
      break;
    case 4:
      a(3, 11.5 + c, 10, 1, s), a(3, 13.5 + c, 10, 1, s), a(3, 15.5 + c, 10, 1, s);
      break;
    case 5:
      a(4.5, 10 + c, 1, 3, r), a(10.5, 10 + c, 1, 3, r), a(4.5, 13 + c, 7, 5, r), a(6.5, 14.5 + c, 3, 2, n.shirt);
      break;
    default:
      a(7.75, 11.5 + c, 0.5, 0.5, r), a(7.75, 13.5 + c, 0.5, 0.5, r), a(7.75, 15.5 + c, 0.5, 0.5, r), a(10, 12 + c, 2, 0.5, r);
      break;
  }
  if (a(11.5, 10 + c, 1.5, 8, l), a(3, 17.5 + c, 10, 0.5, l), n.badge !== void 0 && (a(4, 12.5 + c, 1.5, 1.5, n.badge), a(4, 12.5 + c, 1.5, 0.5, "rgba(255,255,255,0.35)")), a(6, 10 + c, 4, 1, "#f2ece2"), n.lead && (a(7, 11 + c, 2, 5, Lr), a(7, 16 + c, 2, 1, Lr)), t === "type0" || t === "type1") {
    const b = t === "type0" ? 15 : 16;
    a(1, 11 + c, 2, 5, n.shirt), a(13, 11 + c, 2, 5, n.shirt), a(2, b + c, 2, 2, n.skin), a(12, (t === "type0" ? 16 : 15) + c, 2, 2, n.skin);
  } else t === "think0" || t === "think1" ? (a(1, 10, 2, 8, n.shirt), a(1, 18, 2, 1, n.skin), a(12, 11, 2, 5, n.shirt), a(10, t === "think0" ? 9 : 8, 3, 2, n.skin)) : t === "read0" || t === "read1" ? (a(1, 11, 2, 5, n.shirt), a(13, 11, 2, 5, n.shirt), a(4, 12, 8, 6, "#f2ece2"), a(5, t === "read0" ? 13 : 14, 6, 1, "#8b95a1"), a(5, t === "read0" ? 15 : 16, 4, 1, "#8b95a1"), a(3, 15, 1, 2, n.skin), a(12, 15, 1, 2, n.skin)) : t === "hand0" || t === "hand1" ? (a(1, 10, 2, 8, n.shirt), a(1, 18, 2, 1, n.skin), a(13, 5, 2, 7, n.shirt), a(t === "hand0" ? 13 : 14, 3, 2, 2, n.skin)) : t === "cheer0" || t === "cheer1" ? (a(1, 5 + c, 2, 7, n.shirt), a(13, 5 + c, 2, 7, n.shirt), a(1, 3 + c, 2, 2, n.skin), a(13, 3 + c, 2, 2, n.skin)) : t === "talk0" || t === "talk1" ? (a(1, 10, 2, 8, n.shirt), a(1, 18, 2, 1, n.skin), a(13, 10, 2, 3, n.shirt), a(14, t === "talk0" ? 11 : 9, 2, 2, n.shirt), a(15, t === "talk0" ? 10 : 8, 1, 2, n.skin)) : t === "walk0" ? (a(1, 10, 2, 7, n.shirt), a(13, 11, 2, 6, n.shirt), a(1, 17, 2, 1, n.skin), a(13, 17, 2, 1, n.skin)) : t === "walk1" ? (a(1, 11, 2, 6, n.shirt), a(13, 10, 2, 7, n.shirt), a(1, 17, 2, 1, n.skin), a(13, 17, 2, 1, n.skin)) : (a(1, 10 + c, 2, 8, n.shirt), a(13, 10 + c, 2, 8, n.shirt), a(1, 18 + c, 2, 1, n.skin), a(13, 18 + c, 2, 1, n.skin));
  if (n.visitor === !0 && (a(4, 1, 8, 1, "#10161b"), a(3, 3, 1, 4, "#10161b"), a(3, 7, 2, 1, "#7fe3ff"), a(4, 12, 6, 6, "#d9c9a3"), a(6, 11, 2, 1, "#6b5a3a"), a(5, 14, 4, 1, "#6b5a3a"), a(5, 16, 3, 1, "#6b5a3a")), u) {
    a(3, 18, 10, 3, n.pants);
    return;
  }
  t === "walk0" ? (a(4, 18, 3, 4, n.pants), a(9, 18, 3, 5, n.pants), a(3, 22, 4, 1, n.shoe), a(9, 23, 4, 1, n.shoe)) : t === "walk1" ? (a(5, 18, 3, 5, n.pants), a(8, 18, 3, 4, n.pants), a(5, 23, 4, 1, n.shoe), a(8, 22, 4, 1, n.shoe)) : (a(5, 18, 3, 5, n.pants), a(8, 18, 3, 5, n.pants), a(5, 23, 3, 1, n.shoe), a(8, 23, 3, 1, n.shoe));
}
const $r = /* @__PURE__ */ new Map();
function Nc(e, t) {
  return `${e}|${t.hair}|${t.skin}|${t.shirt}|${t.pants}|${t.shoe}|${t.eye}|${t.lead ? 1 : 0}|${t.visitor === !0 ? 1 : 0}|${t.outfit ?? 0}|${t.hairStyle ?? 0}|${t.acc ?? 0}|${t.badge ?? ""}`;
}
function Io(e, t, n) {
  const o = Nc(t, n), a = $r.get(o);
  if (a !== void 0) return a;
  const r = e.createCanvas(Wt * ga, Oe * ga), s = r.getContext("2d");
  return s === null ? null : (Pc(s, t, n), $r.set(o, r), r);
}
const Rr = 12, Bc = 0.4, Dc = 0.4, Pr = 0.6, Nr = 40, Fc = 30, Jo = 11, Oc = 16, zc = 2;
function jc(e) {
  if (!Array.isArray(e)) return [];
  const t = [];
  for (const n of e) {
    if (typeof n != "object" || n === null) continue;
    const o = n, a = o.room_id, r = o.cards;
    if (typeof a != "string" || a === "" || !Array.isArray(r) || !r.every((u) => typeof u == "string")) continue;
    const s = Array.isArray(o.active) ? o.active.filter((u) => typeof u == "string") : [], l = typeof o.name == "string" ? o.name : "";
    t.push({ roomId: a, name: l, cards: [...new Set(r)], active: [...new Set(s)] });
  }
  return t;
}
class Uc {
  seen = /* @__PURE__ */ new Map();
  counter = 0;
  update(t) {
    const n = new Set(t.map((r) => r.roomId));
    for (const r of [...this.seen.keys()])
      n.has(r) || this.seen.delete(r);
    let o = null, a = -1;
    for (const r of t) {
      let s = this.seen.get(r.roomId);
      s === void 0 && (this.counter += 1, s = this.counter, this.seen.set(r.roomId, s)), s > a && (a = s, o = r);
    }
    return o;
  }
}
function Hc(e) {
  const t = Array.from(e.replace(/\s+/g, " ").trim());
  return `项目大会 · ${t.length === 0 ? "未命名" : t.length > Rr ? `${t.slice(0, Rr).join("")}…` : t.join("")}`;
}
function Br(e, t) {
  return e <= 0 || t <= 0 ? 0 : Math.PI * (3 * (e + t) - Math.sqrt((3 * e + t) * (e + 3 * t)));
}
function qc(e) {
  const t = Math.max(0, Math.min(e.w * Bc, e.w / 2 - Wt / 2 - 2)), n = Math.max(0, Math.min(e.h * Dc, e.h / 2 - Oe / 2 - 2)), o = t * Pr, a = n * Pr;
  return {
    outer: { rx: t, ry: n, cap: Math.max(1, Math.floor(Br(t, n) / Nr)) },
    inner: { rx: o, ry: a, cap: Math.max(1, Math.floor(Br(o, a) / Nr)) }
  };
}
function Wc(e, t, n) {
  if (e <= 0) return [];
  const o = t.x + t.w / 2, a = t.y + t.h / 2, r = qc(t), s = Math.min(e, r.outer.cap), l = [{ ring: r.outer, n: s, offset: 0 }];
  e > s && l.push({ ring: r.inner, n: e - s, offset: 0.5 });
  const u = [];
  for (const { ring: c, n: y, offset: b } of l)
    for (let w = 0; w < y; w++) {
      const _ = -Math.PI / 2 + 2 * Math.PI * (w + b) / y, L = o + c.rx * Math.cos(_), d = a + c.ry * Math.sin(_);
      u.push({
        x: Math.round((L - Wt / 2) / n),
        y: Math.round((d - Oe / 2) / n)
      });
    }
  return u;
}
function Gc(e, t, n) {
  const o = e + En + Wt / 2 - Jo / 2, a = t - Oc - n;
  return { x: o + Jo + zc, y: a + Jo / 2 };
}
function Kc(e, t) {
  return { x: e + Fc, y: t + 6, w: Wt, h: Oe };
}
function Dr(e, t) {
  return `asm-${e}-${t}`;
}
const M = {
  outside: "#1d232b",
  wallCap: "#f3f5f8",
  wallFace: "#d7dde5",
  wallShade: "#8e98a6",
  wallSide: "#c9d1db",
  wallSideDark: "#a9b2be",
  doorDark: "#4a5562",
  threshold: "#c3ccd7",
  floorA: "#5d6976",
  floorB: "#58636f",
  rug: "#4a5866",
  rugEdge: "#8fa2b8",
  shelf: "#8b96a4",
  shelfDark: "#5f6a78",
  plantPot: "#7d8895",
  leaf: "#4f7d4a",
  leafHi: "#6f9d5e",
  sofa: "#63768a",
  sofaHi: "#7f93a7",
  sofaDark: "#4d5e70",
  coolerBody: "#e4e9ef",
  coolerWater: "#8cc0dc",
  counter: "#667281",
  counterTop: "#c3cbd5",
  coffee: "#3a424c",
  coffeeLight: "#dfe6ee",
  carpet: "#4a5866",
  carpetDot: "#55657a",
  carpetEdge: "#8fa2b8",
  table: "#8a96a4",
  tableEdge: "#aab4c0",
  chair: "#3e4753",
  screenFrame: "#1d1f24",
  screen: "#0f2a33",
  screenLine: "#6fdcff",
  deskTop: "#eef1f5",
  deskFront: "#c1c9d3",
  monitorFrame: "#1f2227",
  monitorIdle: "#2e3a46",
  monitorOn: "#7fe3ff",
  monitorOff: "#3e4147",
  chairSeat: "#3e4753",
  light: "#5fe3a1",
  lightOff: "#5b5246",
  revokedDesk: "#4a4f57",
  revokedChair: "#353a42",
  tileA: "#d0d7df",
  tileB: "#c7cfd9",
  tileSeam: "#b1bac5",
  weave: "#67747f",
  seam: "#4a5562",
  billiardFelt: "#4b6a5f",
  billiardFeltEdge: "#6d8f82",
  billiardRail: "#7a5a40",
  pocket: "#2a2f36",
  cue: "#c9b08a",
  lampShade: "#e0b25a",
  screenLine2: "#c9a36a",
  screenLine3: "#8fb38a",
  screenDim: "#3f7f8f"
}, wo = ["#b5533c", "#d6a24a", "#4f7a6a", "#5c6e9b", "#c9b08a", "#8a5a7a"];
function ya(e) {
  let t = 0;
  for (let n = 0; n < e.length; n++) t = t * 31 + e.charCodeAt(n) >>> 0;
  return t % 360;
}
function bt(e, t, n, o, a, r, s, l, u) {
  e.fillStyle = u, e.fillRect(t + a * o, n + r * o, s * o, l * o);
}
const I = (e, t, n, o, a, r) => bt(e, 0, 0, 1, t, n, o, a, r);
function Xc(e, t, n) {
  e.width = t.width, e.height = t.height;
  const o = e.getContext("2d");
  if (o === null) return;
  o.imageSmoothingEnabled = !1, I(o, 0, 0, t.width, t.height, M.outside), Yc(o, t.width, t.height);
  const a = new Map(n.map((r) => [r.teamId, r]));
  for (const r of t.rooms) {
    const s = a.get(r.teamId);
    Fr(o, r, s?.hue ?? 30, s?.name ?? null);
  }
  for (const r of t.publics) Fr(o, r, 30, null);
  od(o, t);
}
function Yc(e, t, n) {
  for (let o = 0, a = 0; o < n; o += 16, a++) {
    for (let r = 0, s = 0; r < t; r += 16, s++)
      I(e, r, o, 16, 16, (a + s) % 2 === 0 ? M.tileA : M.tileB);
    I(e, 0, o, t, 1, M.tileSeam);
  }
  for (let o = 0; o < t; o += 16) I(e, o, 0, 1, n, M.tileSeam);
}
function Fr(e, t, n, o) {
  const a = t.rect, r = t.floor, s = a.y + a.h - ne;
  I(e, a.x, a.y, a.w, 3, M.wallCap), I(e, a.x, a.y + 3, a.w, _t - 3, M.wallFace), I(e, a.x, a.y + _t - 2, a.w, 2, M.wallShade);
  const l = (t.index * 137.5 + 18) % 360;
  I(e, a.x, a.y + _t - 5, a.w, 2, t.kind === "team" ? `hsl(${l} 95% 58%)` : `hsl(${n} 30% 52%)`), I(e, a.x, a.y + _t, ee, a.h - _t, M.wallSide), I(e, a.x + a.w - ee, a.y + _t, ee, a.h - _t, M.wallSideDark);
  const u = a.x + Math.floor(a.w / 2) - 7;
  I(e, a.x, s, a.w, ne, M.wallFace), I(e, a.x, s, a.w, 2, M.wallCap), I(e, u, s, 14, ne, M.doorDark), I(e, u, a.y + a.h - 2, 14, 2, M.threshold), Jc(e, r, t.index), Zc(e, t), t.kind === "team" && o !== null && Vc(e, t, o, l);
  for (const c of t.furniture) ed(e, c);
}
function Vc(e, t, n, o) {
  const a = [...t.seats.map(vs), ...t.furniture.map((s) => ({ x: s.x, y: s.y, w: s.w, h: s.h }))], r = rc(t.floor, a, n, (s) => Vn(s, ho), ho);
  if (r !== null) {
    e.font = `bold ${ho}px "JetBrains Mono", "Noto Sans SC", monospace`, e.textBaseline = "top", e.fillStyle = "rgba(8,10,14,.78)";
    for (const [s, l] of [[1, 0], [-1, 0], [0, 1], [0, -1], [1, 1]]) e.fillText(r.text, r.x + s, r.y + l);
    e.fillStyle = `hsl(${o} 100% 64%)`, e.fillText(r.text, r.x, r.y);
  }
}
function Jc(e, t, n) {
  I(e, t.x, t.y, t.w, t.h, n % 2 === 0 ? M.floorA : M.floorB);
  for (let o = t.y, a = 0; o < t.y + t.h; o += 2, a++)
    for (let r = t.x + a % 2 * 2; r < t.x + t.w; r += 4) I(e, r, o, 1, 1, M.weave);
  for (let o = t.x + 24; o < t.x + t.w; o += 24) I(e, o, t.y, 1, t.h, M.seam);
  for (let o = t.y + 24; o < t.y + t.h; o += 24) I(e, t.x, o, t.w, 1, M.seam);
}
function Zc(e, t) {
  if (t.seats.length === 0) return;
  const n = t.seats.map((u) => u.x), o = t.seats.map((u) => u.y), a = Math.min(...n) - 6, r = Math.max(...n) + he + 6, s = Math.min(...o) + 14, l = Math.max(...o) + Te + 2;
  a < t.floor.x || r > t.floor.x + t.floor.w || l > t.floor.y + t.floor.h - 2 || (I(e, a, s, r - a, l - s, M.rug), I(e, a, s, r - a, 1, M.rugEdge), I(e, a, l - 1, r - a, 1, M.rugEdge));
}
function Qc(e, t, n, o, a, r) {
  I(e, t, n, o, a, M.shelf), I(e, t, n, 1, a, M.shelfDark), I(e, t + o - 1, n, 1, a, M.shelfDark);
  for (let s = n + 5; s < n + a - 2; s += 6) {
    I(e, t + 1, s, o - 2, 1, M.shelfDark);
    for (let l = t + 2, u = 0; l < t + o - 3; l += 3, u++) {
      const c = wo[(r + u + s) % wo.length] ?? M.wallFace;
      I(e, l, s - 4, 2, 4, c);
    }
  }
}
function Ts(e, t, n, o, a) {
  I(e, t + 1, n + a - 5, o - 2, 5, M.plantPot), I(e, t, n + 2, o, a - 7, M.leaf), I(e, t + 2, n, o - 4, 3, M.leafHi), I(e, t + Math.floor(o / 2) - 1, n + 2, 2, a - 9, M.leafHi);
}
function Is(e, t, n, o, a) {
  I(e, t, n, o, 4, M.sofaHi), I(e, t, n + 4, o, a - 4, M.sofa), I(e, t, n + 4, 2, a - 4, M.sofaDark), I(e, t + o - 2, n + 4, 2, a - 4, M.sofaDark), I(e, t + 2, n + a - 3, o - 4, 1, M.sofaDark);
}
function td(e, t, n) {
  I(e, t + 1, n - 6, 6, 6, M.coolerWater), I(e, t, n, 8, 16, M.coolerBody), I(e, t + 1, n + 5, 6, 2, M.wallShade);
}
function ed(e, t) {
  const n = Math.floor(t.x + t.y) % 7;
  switch (t.kind) {
    case "sofa":
      Is(e, t.x, t.y, t.w, t.h);
      return;
    case "coffeeTable":
      I(e, t.x, t.y, t.w, t.h - 2, M.table), I(e, t.x, t.y + t.h - 2, t.w, 2, M.tableEdge);
      return;
    case "cooler":
      td(e, t.x, t.y + 6);
      return;
    case "tv":
      I(e, t.x, t.y, t.w, t.h - 5, M.screenFrame), I(e, t.x + 1, t.y + 1, t.w - 2, t.h - 7, M.screen), I(e, t.x + 8, t.y + t.h - 4, 6, 2, M.screenFrame), I(e, t.x + 5, t.y + t.h - 2, 12, 2, M.screenFrame);
      return;
    case "plant":
      Ts(e, t.x, t.y, t.w, t.h);
      return;
    case "bookshelf":
    case "bookWall":
      Qc(e, t.x, t.y, t.w, t.h, n);
      return;
    case "billiardTable":
      I(e, t.x, t.y, t.w, t.h, M.billiardRail), I(e, t.x + 2, t.y + 2, t.w - 4, t.h - 4, M.billiardFelt), I(e, t.x + 2, t.y + 2, t.w - 4, 1, M.billiardFeltEdge);
      for (const [o, a] of [[t.x, t.y], [t.x + t.w - 2, t.y], [t.x, t.y + t.h - 2], [t.x + t.w - 2, t.y + t.h - 2]]) I(e, o, a, 2, 2, M.pocket);
      return;
    case "cueRack":
      I(e, t.x, t.y, t.w, t.h, M.shelfDark);
      for (let o = 0; o < 4; o++) I(e, t.x + 2 + o * 3, t.y, 1, t.h, M.cue);
      return;
    case "bar":
      I(e, t.x, t.y + 3, t.w, t.h - 3, M.counter), I(e, t.x, t.y, t.w, 3, M.counterTop);
      for (let o = 0; o < 4; o++) I(e, t.x + 3 + o * 6, t.y, 2, 2, wo[(n + o) % wo.length] ?? M.wallFace);
      return;
    case "longTable":
      I(e, t.x, t.y, t.w, t.h - 3, M.table), I(e, t.x, t.y + t.h - 3, t.w, 3, M.tableEdge);
      return;
    case "whiteboard":
      nd(e, t.x, t.y, t.w, t.h);
      return;
    case "lamp":
      I(e, t.x + 2, t.y + 2, 2, 5, M.shelfDark), I(e, t.x, t.y, t.w, 2, M.lampShade);
      return;
  }
}
function nd(e, t, n, o, a) {
  I(e, t, n, o, a, "#8c7757"), I(e, t + 1, n + 1, o - 2, a - 2, "#eef0ea"), I(e, t + 4, n + 4, o - 12, 1, "#5c7fb0"), I(e, t + 4, n + 7, o - 16, 1, "#c4604a"), I(e, t + o - 6, n + 9, 3, 2, "#5c7fb0");
}
function od(e, t) {
  const n = t.chief, o = t.chiefFloor;
  I(e, n.x, n.y, n.w, 3, M.wallCap), I(e, n.x, n.y + 3, n.w, _t - 3, M.wallFace), I(e, n.x, n.y + _t - 2, n.w, 2, M.wallShade), I(e, n.x, n.y + _t, ee, n.h - _t, M.wallSide), I(e, n.x + n.w - ee, n.y + _t, ee, n.h - _t, M.wallSideDark), I(e, n.x, n.y + n.h - ne, n.w, ne, M.wallFace), I(e, n.x, n.y + n.h - ne, n.w, 2, M.wallCap), I(e, o.x, o.y, o.w, o.h, M.carpet);
  for (let b = o.y + 2; b < o.y + o.h - 2; b += 6)
    for (let w = o.x + (b / 6 % 2 === 0 ? 2 : 5); w < o.x + o.w - 2; w += 6) I(e, w, b, 2, 2, M.carpetDot);
  I(e, o.x + 3, o.y + 3, o.w - 6, 1, M.carpetEdge), I(e, o.x + 3, o.y + o.h - 4, o.w - 6, 1, M.carpetEdge);
  const a = Math.floor(o.w * 0.5), r = o.x + Math.floor((o.w - a) / 2);
  I(e, r, o.y + 3, a, 14, M.screenFrame), I(e, r + 2, o.y + 5, a - 4, 10, M.screen);
  for (let b = 0; b < 3; b++) I(e, r + 5, o.y + 7 + b * 3, Math.max(4, a - 14 - b * 12), 1, M.screenLine);
  const s = Math.floor(o.w * 0.5), l = Math.floor(o.h * 0.26), u = o.x + Math.floor((o.w - s) / 2), c = o.y + Math.floor(o.h * 0.48);
  I(e, u, c, s, l, M.table), I(e, u, c + l - 2, s, 2, M.tableEdge);
  const y = Math.max(2, Math.floor(s / 14));
  for (let b = 0; b < y; b++) {
    const w = u + 4 + Math.floor((s - 8) * b / y);
    I(e, w, c - 6, 6, 4, M.chair), I(e, w, c + l + 2, 6, 4, M.chair);
  }
  Is(e, o.x + 5, o.y + o.h - 14, 26, 11), Ts(e, o.x + o.w - 15, o.y + o.h - 22, 11, 19), I(e, o.x + o.w - 44, o.y + o.h - 14, 30, 8, M.counter), I(e, o.x + o.w - 44, o.y + o.h - 15, 30, 2, M.counterTop), I(e, o.x + o.w - 38, o.y + o.h - 22, 8, 7, M.coffee), I(e, o.x + o.w - 37, o.y + o.h - 20, 2, 2, M.coffeeLight);
}
function ad(e, t, n) {
  const { ox: o, oy: a, zoom: r, world: s } = n;
  e.imageSmoothingEnabled = !1, e.save(), e.beginPath(), e.rect(o, a, s.width * r, s.height * r), e.clip(), rd(e, t, n), e.restore(), id(e, n);
}
function rd(e, t, n) {
  const { ox: o, oy: a, zoom: r, world: s } = n;
  e.drawImage(t, o, a, s.width * r, s.height * r);
  for (const u of s.rooms) {
    const c = n.roomBusy[u.index] === !0;
    bt(e, o, a, r, u.rect.x + u.rect.w - 9, u.rect.y + u.rect.h - ne + 3, 4, 3, c ? M.light : M.lightOff);
  }
  for (const u of s.rooms)
    for (const c of u.furniture) c.kind === "tv" && sd(e, n, c);
  const l = new Map(n.seats.map((u) => [u.cardId, u]));
  for (const u of s.rooms)
    for (const c of u.seats) {
      const y = l.get(c.cardId);
      y !== void 0 && dd(e, n, c.x, c.y, y);
    }
  for (const u of s.rooms)
    for (const c of u.seats) {
      const y = l.get(c.cardId);
      y === void 0 || !y.hovered && !y.selected || ld(e, n, c.x, c.y, y.selected ? "#ffd27a" : "#ffffff");
    }
  ud(e, n);
}
function sd(e, t, n) {
  const { ox: o, oy: a, zoom: r, now: s } = t, l = Math.floor(s / 1e3) % 4, u = n.x + 2, c = n.y + 2;
  [
    [M.screenLine, 6 + l * 2],
    [M.screenLine2, 10 - l],
    [M.screenLine3, 4 + l * 5 % 9],
    [M.screenDim, 8 + l]
  ].forEach(([b, w], _) => bt(e, o, a, r, u, c + _ * 2, Math.min(w, 16), 1, b));
}
function id(e, t) {
  const n = new Map(t.seats.map((o) => [o.cardId, o]));
  for (const o of t.world.rooms)
    for (const a of o.seats) {
      const r = n.get(a.cardId);
      if (!(r === void 0 || r.state !== "active")) {
        if (r.act !== null) {
          r.away || Cs(e, t, a.x, a.y, r.act);
          continue;
        }
        r.active === null || r.active <= 0 || Ia(e, t, a.x + En + Wt / 2, a.y, r.tool ?? "处理中");
      }
    }
  for (const o of t.world.rooms)
    for (const a of o.seats) {
      const r = n.get(a.cardId);
      r !== void 0 && r.isLead && r.state !== "revoked" && fd(e, t, a.x, a.y, r);
    }
  if (t.meeting !== null) {
    const o = t.world.chief;
    As(e, t, o.x + o.w / 2, o.y - 2, t.meeting);
  }
}
function ld(e, t, n, o, a) {
  const { ox: r, oy: s, zoom: l } = t;
  bt(e, r, s, l, n, o - 1, he, 1, a), bt(e, r, s, l, n, o + Te - 1, he, 1, a), bt(e, r, s, l, n, o - 1, 1, Te + 1, a), bt(e, r, s, l, n + he - 1, o - 1, 1, Te + 1, a);
}
function Cs(e, t, n, o, a, r = !0) {
  const { ox: s, oy: l, zoom: u, now: c } = t, y = Math.floor(c / 320), b = t.overlay ?? e, w = (A, D, P, W, X) => bt(b, s, l, u, A, D, P, W, X), _ = n + En + Wt / 2, L = y % 4 === 0 ? 1 : 0, d = Math.round(_ - 5.5), B = o - 16 - L;
  if (Tc(w, d, B, a.kind, y), Ic(w, d, o - 3, a.kind, y), cd(e, t, n, o, L, ks(a)), a.saying !== "" && (a.kind === "think" || a.kind === "done") && Ia(e, t, _, B - 9, a.saying), r && a.origin === "ask") {
    const A = Kc(n, o), D = A.x, P = A.y, W = a.kind !== "done" && a.kind !== "failed", X = W ? y % 2 === 0 ? "talk0" : "talk1" : "stand", st = Io(Co, X, Cc);
    st !== null && (e.imageSmoothingEnabled = !1, e.drawImage(st, s + D * u, l + P * u, Wt * u, Oe * u)), W && (_s(w, D + 2, P - 13, "#ffd98a"), Ss(w, D + 4, P - 11, Sc)), a.asker !== null && As(e, t, D + Wt / 2, P + Oe + 14, a.asker.length > 8 ? a.asker.slice(0, 8) + "…" : a.asker);
  }
}
function As(e, t, n, o, a) {
  const r = t.overlay ?? e, { ox: s, oy: l, zoom: u, dpr: c } = t, y = Math.round(10 * c), b = Math.round(3 * c), w = Math.ceil(Vn(a, y)) + b * 2, _ = y + b * 2, L = Math.round(s + n * u - w / 2), d = Math.round(l + o * u - _);
  r.fillStyle = "rgba(24,20,16,0.9)", r.fillRect(L, d, w, _), r.fillStyle = "#f4ece0", r.font = `${y}px "JetBrains Mono", "Noto Sans SC", monospace`, r.textBaseline = "middle", r.fillText(a, L + b, d + _ / 2);
}
function cd(e, t, n, o, a, r) {
  const s = t.overlay ?? e, { ox: l, oy: u, zoom: c, dpr: y } = t, b = Math.round(10 * y), w = Math.round(3 * y), _ = Math.ceil(Vn(r, b)) + w * 2, L = b + w * 2, d = Gc(n, o, a), B = Math.round(l + d.x * c), A = Math.round(u + d.y * c - L / 2);
  s.fillStyle = "rgba(24,20,16,0.9)", s.fillRect(B, A, _, L), s.fillStyle = "#f4ece0", s.font = `${b}px "JetBrains Mono", "Noto Sans SC", monospace`, s.textBaseline = "middle", s.fillText(r, B + w, A + L / 2);
}
const Co = {
  createCanvas(e, t) {
    const n = document.createElement("canvas");
    return n.width = e, n.height = t, n;
  }
};
function lo(e, t, n, o, a, r, s, l) {
  if (s) {
    bt(e, t, n, o, a + 2, r + 18, 32, 4, M.revokedDesk), bt(e, t, n, o, a + 2, r + 22, 32, 8, M.revokedDesk);
    return;
  }
  bt(e, t, n, o, a + 2, r + 18, 32, 4, M.deskTop), bt(e, t, n, o, a + 2, r + 22, 32, 8, M.deskFront), bt(e, t, n, o, a + 26, r + 12, 8, 7, M.monitorFrame), bt(e, t, n, o, a + 27, r + 13, 6, 4, l), bt(e, t, n, o, a + 29, r + 19, 2, 1, M.monitorFrame), bt(e, t, n, o, a + 6, r + 17, 3, 3, "#e8e1d4");
}
function dd(e, t, n, o, a) {
  const { ox: r, oy: s, zoom: l, now: u } = t;
  if (a.away) {
    bt(e, r, s, l, n + 8, o + 14, 20, 10, M.chairSeat), lo(e, r, s, l, n, o, !1, M.monitorOff), a.open > 0 && Or(e, t, n + 30, o - 2, a.open);
    return;
  }
  if (a.state === "revoked") {
    bt(e, r, s, l, n + 8, o + 14, 20, 10, M.revokedChair), lo(e, r, s, l, n, o, !0, M.monitorOff);
    return;
  }
  const c = a.state === "active" ? a.act : null, y = c !== null || a.state === "active" && a.active !== null && a.active > 0, b = (a.index * 997 + a.roomIndex * 131) % 9e3, w = Math.floor(u / 320);
  let _ = c !== null ? Ms(c.kind, w) : y ? Math.floor(u / 280) % 2 === 0 ? "type0" : "type1" : Math.floor((u + b) / 2600) % 2 === 0 ? "sit0" : "sit1", L = 0, d = !0;
  if (!y && a.state === "active") {
    const j = (u + b) % 14e3;
    j >= 9e3 && j < 1e4 ? (_ = "stand", d = !1) : j >= 1e4 && j < 11800 && (_ = Math.floor(u / 240) % 2 === 0 ? "walk0" : "walk1", L = j < 10900 ? Math.floor((j - 1e4) / 180) : Math.floor((11800 - j) / 180), d = !1);
  }
  const B = a.hue, A = Ta(a.cardId, B, a.isLead), D = a.state === "active" ? A : Rc(), P = c !== null ? Mc(c.kind, w) : y ? M.monitorOn : a.state === "paused" ? M.monitorOff : M.monitorIdle;
  bt(e, r, s, l, n + 8, o + 14, 20, 10, M.chairSeat), a.isLead && (bt(e, r, s, l, n + 6, o + 7, 1, 10, M.shelfDark), bt(e, r, s, l, n + 7, o + 7, 4, 3, M.lampShade), bt(e, r, s, l, n + 7, o + 10, 2, 1, "#c9962e"));
  const W = n + En + L, X = Io(Co, _, D), st = () => {
    X !== null && (e.imageSmoothingEnabled = !1, e.drawImage(X, r + W * l, s + o * l, Wt * l, Oe * l));
  };
  d ? (st(), lo(e, r, s, l, n, o, !1, P)) : (lo(e, r, s, l, n, o, !1, P), st()), a.open > 0 && Or(e, t, n + 30, o - 2, a.open);
}
function ud(e, t) {
  const { ox: n, oy: o, zoom: a, now: r } = t, s = Math.floor(r / 320);
  for (const l of t.walkers) {
    const u = Ta(l.cardId, l.hue, l.isLead);
    let c;
    l.hold ? c = l.act !== null ? Ms(l.act.kind, s) : "stand" : c = l.phase === "talk" ? "stand" : Math.floor(r / 240) % 2 === 0 ? "walk0" : "walk1";
    const y = Io(Co, c, u);
    y !== null && (e.imageSmoothingEnabled = !1, e.drawImage(y, n + l.x * a, o + l.y * a, Wt * a, Oe * a)), l.hold && l.act !== null && Cs(e, t, l.x - En, l.y, l.act, !1), l.text !== null && Ia(e, t, l.x + Wt / 2, l.y, l.text);
  }
}
function fd(e, t, n, o, a) {
  const r = t.overlay ?? e, { ox: s, oy: l, zoom: u, dpr: c } = t, y = Math.round(9 * c), b = Math.round(3 * c), w = "队长", _ = Math.ceil(Vn(w, y)) + b * 2, L = y + b * 2, d = n + En + Wt / 2, B = a.state === "active" && a.act !== null && !a.away, A = a.state === "active" && a.act === null && a.active !== null && a.active > 0;
  let D;
  B ? D = Math.round(s + (Math.round(d - 5.5) - 2) * u - _) : A ? D = Math.round(s + (d - 6) * u - _) : D = Math.round(s + d * u - _ / 2);
  const P = Math.round(l + (o - 5) * u - L);
  r.fillStyle = M.lampShade, r.fillRect(D, P, _, L), r.fillStyle = "#1d232b", r.font = `bold ${y}px "JetBrains Mono", "Noto Sans SC", monospace`, r.textBaseline = "middle", r.fillText(w, D + b, P + L / 2);
}
function Or(e, t, n, o, a) {
  const { ox: r, oy: s, zoom: l, dpr: u } = t, c = a > 9 ? "9+" : String(a), y = Math.round(9 * u), b = Math.round((c.length * 6 + 6) * u), w = Math.round(11 * u), _ = Math.round(r + n * l), L = Math.round(s + o * l);
  e.fillStyle = "#f2c14e", e.fillRect(_, L, b, w), e.fillStyle = "#1d232b", e.font = `${y}px "JetBrains Mono", monospace`, e.textBaseline = "middle", e.fillText(c, _ + Math.round(3 * u), L + w / 2);
}
function Vn(e, t) {
  let n = 0;
  for (const o of e) n += o.charCodeAt(0) > 255 ? t : t * 0.62;
  return n;
}
function hd(e) {
  return e.length > 14 ? `${e.slice(0, 13)}…` : e;
}
function Ia(e, t, n, o, a) {
  const r = t.overlay ?? e, { ox: s, oy: l, zoom: u, dpr: c } = t, y = Math.round(11 * c), b = hd(a), w = Math.round(5 * c), _ = Math.ceil(Vn(b, y)) + w * 2, L = y + w * 2, d = Math.round(s + n * u - _ / 2), B = Math.round(l + o * u - L - 8 * c);
  r.fillStyle = "rgba(30,24,18,0.94)", r.fillRect(d, B, _, L), r.fillStyle = "#e0b25a", r.fillRect(d, B + L - 1, _, 1), r.fillStyle = "#f4ece0", r.font = `${y}px "JetBrains Mono", "Noto Sans SC", monospace`, r.textBaseline = "middle", r.fillText(b, d + w, B + L / 2);
}
function pd(e, t, n) {
  const o = document.createElement("canvas");
  o.width = Wt, o.height = Oe, o.className = "bo-avatar-px";
  const a = o.getContext("2d"), r = Io(Co, "sit0", Ta(e, ya(t ?? "-"), n));
  return a !== null && r !== null && (a.imageSmoothingEnabled = !1, a.drawImage(r, 0, 0, Wt, Oe)), o;
}
const zr = 80, jr = 2e3, bd = /^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?)?$/, Ao = ["backlog", "todo", "in_progress", "in_review", "done", "blocked"], Es = ["low", "normal", "high"], md = ["todo", "in_progress", "in_review", "blocked"];
function Fe(e) {
  return typeof e == "object" && e !== null && !Array.isArray(e);
}
function ct(e, t = 400) {
  return typeof e == "string" ? e.slice(0, t) : null;
}
function va(e) {
  return Array.isArray(e) ? e.filter((t) => typeof t == "string").slice(0, 20) : [];
}
function gd(e) {
  return e === "report" || e === "review" || e === "reply" ? e : "comment";
}
function yd(e) {
  if (!Fe(e)) return null;
  const t = typeof e.round == "number" && Number.isFinite(e.round) ? Math.max(0, Math.floor(e.round)) : 0, n = e.verdict === "approve" || e.verdict === "rework" ? e.verdict : null;
  return { round: t, verdict: n, by: ct(e.by, 200), at: ct(e.at, 40) };
}
function wa(e) {
  if (!Fe(e)) return null;
  const t = ct(e.id, 80), n = e.status, o = e.priority ?? "normal", a = e.kind ?? "task";
  if (!t || !Ao.includes(n) || !Es.includes(o) || a !== "task" && a !== "message") return null;
  const r = [];
  if (Array.isArray(e.messages))
    for (const c of e.messages) {
      if (!Fe(c)) continue;
      const y = ct(c.text, 2200);
      y && r.push({ at: ct(c.at, 40), by: ct(c.by, 200) ?? "user", text: y, mentions: va(c.mentions), kind: gd(c.kind) });
    }
  const s = [];
  if (Array.isArray(e.history))
    for (const c of e.history)
      Fe(c) && ct(c.action, 200) && s.push({ at: ct(c.at, 40), by: ct(c.by, 200) ?? "user", action: ct(c.action, 200) });
  const l = ct(e.team_id, 200), u = Array.isArray(e.teams) ? va(e.teams) : l ? [l] : [];
  return l && !u.includes(l) && u.unshift(l), {
    id: t,
    cardId: ct(e.card_id, 200),
    teamId: l,
    teams: u,
    projectId: ct(e.project_id, 80),
    reviewerCard: ct(e.reviewer_card, 200),
    reviewer: ct(e.reviewer, 200),
    review: yd(e.review),
    from: ct(e.from, 200) ?? "user",
    kind: a,
    title: ct(e.title, 200) ?? "",
    body: ct(e.body, 2200) ?? "",
    priority: o,
    due: ct(e.due, 40),
    status: n,
    createdBy: ct(e.created_by, 200) ?? "user",
    createdAt: ct(e.created_at, 40),
    updatedAt: ct(e.updated_at, 40),
    cancelled: e.cancelled === !0,
    unclaimed: e.unclaimed === !0,
    reason: ct(e.reason, 400),
    comments: r,
    history: s
  };
}
function vd(e) {
  if (!Fe(e) || !Array.isArray(e.tasks)) return null;
  const t = [];
  for (const n of e.tasks) {
    const o = wa(n);
    o !== null && t.push(o);
  }
  return t;
}
function wd(e) {
  const t = /* @__PURE__ */ new Map();
  for (const n of e)
    n.cancelled || n.cardId === null || !md.includes(n.status) || t.set(n.cardId, (t.get(n.cardId) ?? 0) + 1);
  return t;
}
function xd(e, t) {
  const n = e.filter((o) => !o.cancelled && (t.teamId === null || o.teamId === t.teamId));
  return Ao.map((o) => ({
    status: o,
    label: Gn(o),
    tasks: n.filter((a) => a.status === o)
  }));
}
function kd(e) {
  return [...new Set(e.map((t) => t.teamId).filter((t) => t !== null))].sort();
}
function Md(e, t, n) {
  return !Ao.includes(t) || e.status === t ? "none" : "write";
}
function Eo(e) {
  const t = [], n = e.title.trim();
  return n || t.push("标题不能为空"), n.length > zr && t.push(`标题不超过 ${zr} 字`), e.body.trim().length > jr && t.push(`说明不超过 ${jr} 字`), Es.includes(e.priority) || t.push("优先级只能是 低 / 普通 / 高"), e.due.trim() !== "" && !bd.test(e.due.trim()) && t.push("截止时间格式应为 2026-11-20 或 2026-11-20T18:00"), t;
}
function Gn(e) {
  return { backlog: "待规划", todo: "待开始", in_progress: "进行中", in_review: "待审核", done: "已完成", blocked: "阻塞" }[e];
}
function Zo(e) {
  return { low: "低", normal: "普通", high: "高" }[e];
}
const _d = 6;
function Sd(e, t, n) {
  return { dragging: Math.hypot(t - e.x0, n - e.y0) > _d };
}
function Ur(e, t, n) {
  for (const o of e)
    if (t >= o.left && t <= o.right && n >= o.top && n <= o.bottom) return o.status;
  return null;
}
function Td(e) {
  return Fe(e) && Fe(e.task) ? wa(e.task) : wa(e);
}
function Id(e) {
  if (e.by === "system") return { tone: "system", label: "系统" };
  const t = { report: "汇报", review: "审核", reply: "回复", comment: "评论", system: "系统" };
  return { tone: e.kind, label: t[e.kind] };
}
const xo = 40, Ls = "bo-board-project";
function Cd(e) {
  return typeof e == "number" && Number.isFinite(e) && e > 0 ? Math.floor(e) : 0;
}
function $s(e) {
  if (!Fe(e)) return null;
  const t = ct(e.id, 80);
  if (!t) return null;
  const n = e.counts, o = Fe(n) ? n : {}, a = ["backlog", "todo", "in_progress", "in_review", "blocked"].reduce((r, s) => r + Cd(o[s]), 0);
  return { id: t, name: ct(e.name, 80) ?? t, desc: ct(e.desc, 300) ?? "", teams: va(e.teams), archived: e.archived === !0, open: a };
}
function Ad(e) {
  if (!Fe(e) || !Array.isArray(e.projects)) return null;
  const t = [];
  for (const n of e.projects) {
    const o = $s(n);
    o !== null && t.push(o);
  }
  return t;
}
function Ed(e, t) {
  return t === "all" ? !0 : t === "none" ? e.projectId === null : e.projectId === t;
}
function Ld(e, t, n) {
  const o = (a) => a === "all" || a === "none" || n.some((r) => r.id === a && !r.archived);
  return e !== null && o(e) ? e : e === null && t !== null && o(t) ? t : "all";
}
function Rs(e) {
  const t = e.trim();
  return t ? t.length > xo ? `项目名字不超过 ${xo} 字` : "" : "项目名字不能为空";
}
function $d(e, t, n) {
  const o = new Map(e.map((l) => [l.cardId, l])), a = /* @__PURE__ */ new Set(), r = [], s = (l) => {
    if (l === null || a.has(l)) return;
    const u = o.get(l);
    u !== void 0 && (a.add(l), r.push({ cardId: l, name: u.name.trim() || l }));
  };
  for (const l of e)
    l.teamId !== null && t.includes(l.teamId) && s(l.cardId);
  for (const l of n) s(l);
  return r;
}
function Rd(e, t) {
  const n = e.slice(0, Math.max(0, Math.min(t, e.length))), o = n.lastIndexOf("@");
  if (o < 0) return null;
  const a = n.slice(o + 1);
  return /\s/.test(a) || o > 0 && /[A-Za-z0-9]/.test(n.charAt(o - 1)) ? null : { start: o, query: a };
}
function Hr(e, t) {
  const n = t.trim().toLowerCase();
  return e.filter((o) => n === "" || o.name.toLowerCase().includes(n)).slice(0, 8);
}
function Pd(e, t, n, o) {
  const a = `@${o} `, r = Math.max(n.start, Math.min(t, e.length));
  return { text: e.slice(0, n.start) + a + e.slice(r), caret: n.start + a.length };
}
function Nd(e, t) {
  const n = [];
  for (const o of t) {
    const a = o.name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    new RegExp(`@${a}(?=$|[\\s,，.。!！?？:：;；])`).test(e) && !n.includes(o.cardId) && n.push(o.cardId);
  }
  return n;
}
const Ie = "/api/bot-tasks", Lo = "/api/bot-projects";
class wt extends Error {
  constructor(t) {
    super(t), this.name = "OpError";
  }
}
function ko(e, t) {
  if (!e) throw new wt(`${t}：没有选中身份卡`);
}
async function Bd(e, t, n, o = null) {
  ko(t, "分配任务");
  const a = Eo(n);
  if (a.length > 0) throw new wt(a.join("；"));
  await e(Ie, {
    method: "POST",
    body: {
      card_id: t,
      kind: "task",
      from: "user",
      title: n.title.trim(),
      body: n.body.trim(),
      priority: n.priority,
      due: n.due.trim() || null,
      // Sent only when there is a project: an old backend and "未归项目" get the body it always got.
      ...o === null ? {} : { project_id: o }
    }
  });
}
async function Dd(e, t, n, o) {
  if (ko(t, "发起交流"), ko(n, "发起交流"), t === n) throw new wt("不能给自己留言");
  const a = o.trim();
  if (!a) throw new wt("留言不能为空");
  const r = Eo({ title: a.slice(0, 80), body: a.length > 80 ? a : "", priority: "normal", due: "" });
  if (r.length > 0) throw new wt(r.join("；"));
  await e(Ie, {
    method: "POST",
    body: { card_id: n, kind: "message", from: t, title: a.slice(0, 80), body: a.length > 80 ? a : "", priority: "normal" }
  });
}
async function qn(e, t, n) {
  if (!t) throw new wt("没有选中任务");
  await e(`${Ie}/${encodeURIComponent(t)}`, { method: "PATCH", body: { status: n } });
}
async function qr(e, t) {
  if (!t) throw new wt("没有选中任务");
  await e(`${Ie}/${encodeURIComponent(t)}`, { method: "PATCH", body: { cancel: !0 } });
}
async function Fd(e, t, n) {
  if (!t) throw new wt("没有选中任务");
  ko(n, "分配负责人"), await e(`${Ie}/${encodeURIComponent(t)}/assign`, { method: "POST", body: { card_id: n } });
}
async function Od(e, t, n, o = []) {
  if (!t) throw new wt("没有选中任务");
  const a = n.trim();
  if (!a) throw new wt("评论不能为空");
  if (a.length > 2e3) throw new wt("评论不超过 2000 字");
  await e(`${Ie}/${encodeURIComponent(t)}/comments`, { method: "POST", body: { text: a, mentions: o } });
}
async function Wr(e, t, n) {
  if (!t) throw new wt("没有选中任务");
  const o = n.trim();
  if (!o) throw new wt("阻塞要写明原因");
  await e(`${Ie}/${encodeURIComponent(t)}`, { method: "PATCH", body: { status: "blocked", note: o } });
}
async function zd(e, t, n) {
  const o = Eo(t);
  if (o.length > 0) throw new wt(o.join("；"));
  if (n.teams.length === 0 && !n.cardId) throw new wt("选一个协作团队，或指定一个负责人");
  if (n.reviewerCard !== null && n.reviewerCard === n.cardId) throw new wt("审核人不能和负责人是同一个人");
  await e(Ie, {
    method: "POST",
    body: {
      kind: "task",
      from: "user",
      title: t.title.trim(),
      body: t.body.trim(),
      priority: t.priority,
      due: t.due.trim() || null,
      team_id: n.teams[0] ?? null,
      teams: n.teams,
      card_id: n.cardId,
      reviewer_card: n.reviewerCard,
      project_id: n.projectId
    }
  });
}
async function jd(e, t, n) {
  const o = Rs(t);
  if (o !== "") throw new wt(o);
  const a = await e(Lo, { method: "POST", body: { name: t.trim(), teams: n } });
  return $s(a);
}
async function Ud(e, t, n) {
  if (!t) throw new wt("没有选中项目");
  const o = Rs(n);
  if (o !== "") throw new wt(o);
  await e(`${Lo}/${encodeURIComponent(t)}`, { method: "PATCH", body: { name: n.trim() } });
}
async function Hd(e, t) {
  if (!t) throw new wt("没有选中项目");
  await e(`${Lo}/${encodeURIComponent(t)}`, { method: "PATCH", body: { archived: !0 } });
}
async function qd(e, t) {
  if (!t) throw new wt("没有选中任务");
  await e(`${Ie}/${encodeURIComponent(t)}/claim`, { method: "POST", body: {} });
}
let Gr = 0;
const Mn = /* @__PURE__ */ new Map(), Wd = 512;
function Gd(e, t, n) {
  const o = n ?? new Uint8Array(e * t);
  return Gr += 1, { w: e, h: t, blocked: o, id: Gr };
}
function Kd(e, t) {
  return t.x >= 0 && t.y >= 0 && t.x < e.w && t.y < e.h;
}
function Kr(e, t) {
  return Kd(e, t) && e.blocked[t.y * e.w + t.x] === 0;
}
function Qo(e, t, n, o, a) {
  for (let r = Math.max(0, n); r < Math.min(e.h, a); r++)
    for (let s = Math.max(0, t); s < Math.min(e.w, o); s++) e.blocked[r * e.w + s] = 1;
}
function Xr(e, t, n, o, a) {
  for (let r = Math.max(0, n); r < Math.min(e.h, a); r++)
    for (let s = Math.max(0, t); s < Math.min(e.w, o); s++) e.blocked[r * e.w + s] = 0;
}
function Yn(e, t, n = 12) {
  if (Kr(e, t)) return t;
  for (let o = 1; o <= n; o++)
    for (let a = -o; a <= o; a++)
      for (let r = -o; r <= o; r++) {
        if (Math.abs(r) + Math.abs(a) !== o) continue;
        const s = { x: t.x + r, y: t.y + a };
        if (Kr(e, s)) return s;
      }
  return null;
}
class Xd {
  items = [];
  get size() {
    return this.items.length;
  }
  push(t, n) {
    const o = this.items;
    o.push({ k: t, v: n });
    let a = o.length - 1;
    for (; a > 0; ) {
      const r = a - 1 >> 1, s = o[r], l = o[a];
      if (s.k <= l.k) break;
      o[r] = l, o[a] = s, a = r;
    }
  }
  pop() {
    const t = this.items, n = t[0], o = t.pop();
    if (t.length > 0) {
      t[0] = o;
      let a = 0;
      for (; ; ) {
        const r = 2 * a + 1, s = r + 1;
        let l = a;
        if (r < t.length && t[r].k < t[l].k && (l = r), s < t.length && t[s].k < t[l].k && (l = s), l === a) break;
        const u = t[a];
        t[a] = t[l], t[l] = u, a = l;
      }
    }
    return n.v;
  }
}
function Mo(e, t, n) {
  const o = Yn(e, t, 24), a = Yn(e, n, 24);
  if (o === null || a === null) return null;
  const r = `${e.id}:${o.x},${o.y}>${a.x},${a.y}`;
  if (Mn.has(r)) return Mn.get(r) ?? null;
  const s = Yd(e, o, a);
  return Mn.size >= Wd && Mn.delete(Mn.keys().next().value), Mn.set(r, s), s;
}
function Yd(e, t, n) {
  const o = e.w * e.h, a = new Float64Array(o).fill(1 / 0), r = new Int32Array(o).fill(-1), s = new Uint8Array(o), l = t.y * e.w + t.x, u = n.y * e.w + n.x, c = (w) => Math.abs(w % e.w - n.x) + Math.abs(Math.floor(w / e.w) - n.y), y = new Xd();
  a[l] = 0, y.push(c(l), l);
  const b = [1, -1, e.w, -e.w];
  for (; y.size > 0; ) {
    const w = y.pop();
    if (w === u) {
      const L = [];
      for (let d = u; d !== -1; d = r[d]) L.push({ x: d % e.w, y: Math.floor(d / e.w) });
      return L.reverse();
    }
    if (s[w]) continue;
    s[w] = 1;
    const _ = w % e.w;
    for (const L of b) {
      const d = L === 1 ? _ + 1 : L === -1 ? _ - 1 : _, B = w + L;
      if (B < 0 || B >= o || L === 1 && d >= e.w || L === -1 && _ === 0 || e.blocked[B] === 1 || s[B]) continue;
      const A = a[w] + 1;
      A < a[B] && (a[B] = A, r[B] = w, y.push(A + c(B), B));
    }
  }
  return null;
}
const xa = 6, Vd = 6e4, Cn = 110, Yr = 4500, Jd = 2500, Zd = 12, Qd = 0.1;
function ta(e) {
  return `${e.kind}|${e.fromCard ?? "-"}|${e.toCard}|${e.text}`;
}
function tu(e, t, n) {
  if (e === null) return [];
  const o = new Set(e.map((s) => s.id)), a = [], r = new Map(e.map((s) => [s.id, s]));
  for (const s of t) {
    if (s.cancelled || s.cardId === null)
      continue;
    const l = r.get(s.id);
    if (l !== void 0 && l.cardId === null && (s.status === "todo" || s.status === "in_progress")) {
      a.push({ key: `claim-${s.id}-${s.cardId}`, kind: "task", fromCard: null, toCard: s.cardId, text: s.title });
      continue;
    }
    if (o.has(s.id)) continue;
    const u = s.createdAt === null ? NaN : Date.parse(s.createdAt);
    Number.isFinite(u) && n - u > Vd || (s.from === "user" ? a.push({ key: s.id, kind: "task", fromCard: null, toCard: s.cardId, text: s.title }) : s.from !== s.cardId && a.push({ key: s.id, kind: "chat", fromCard: s.from, toCard: s.cardId, text: s.title }));
  }
  return a;
}
function eu(e, t, n = xa) {
  const o = Math.ceil(e.width / n) + 1, a = Math.ceil(e.height / n) + 1, r = Gd(o, a), s = (u) => [
    Math.floor(u.x / n),
    Math.floor(u.y / n),
    Math.ceil((u.x + u.w) / n),
    Math.ceil((u.y + u.h) / n)
  ], l = (u, c, y) => {
    const [b, w, _, L] = s(u);
    Qo(r, b, w, _, L);
    const [d, B, A, D] = s(c);
    Xr(r, d, B, A, D);
    for (const X of y) {
      if (!Ql(X.kind)) continue;
      const [st, j, ut, mt] = s({ x: X.x, y: X.y, w: X.w, h: X.h });
      Qo(r, st, j, ut, mt);
    }
    const P = u.x + Math.floor(u.w / 2) - 7, W = u.y + u.h - ne;
    Xr(r, Math.floor(P / n), Math.floor(W / n), Math.ceil((P + 14) / n), Math.ceil((u.y + u.h) / n));
  };
  for (const u of e.rooms) l(u.rect, u.floor, u.furniture);
  for (const u of e.publics) l(u.rect, u.floor, u.furniture);
  l(e.chief, e.chiefFloor, []);
  for (const u of t) {
    const [c, y, b, w] = s({ x: u.x, y: u.y, w: he, h: Te });
    Qo(r, c, y, b, w);
  }
  return { grid: r, tile: n };
}
function Kn(e, t) {
  const n = Math.floor((t.x + he / 2) / e.tile), o = Math.floor((t.y + Te + 2) / e.tile);
  return Yn(e.grid, { x: n, y: o }, 24);
}
function nu(e, t) {
  const n = t.chiefFloor;
  return Yn(e.grid, { x: Math.floor((n.x + n.w / 2) / e.tile), y: Math.floor((n.y + n.h / 2) / e.tile) }, 24);
}
function ea(e, t, n, o, a, r) {
  const s = [], l = Math.max(0, Zd - r.filter((c) => c.kind !== "assembly").length), u = new Set(r.filter((c) => c.kind === "assembly").map((c) => c.walkerCard));
  for (const c of e) {
    if (s.length >= l) break;
    const y = t(c.toCard);
    if (y === null) continue;
    if (c.kind === "task") {
      if (u.has(c.toCard)) continue;
      const d = Kn(n, y), B = nu(n, o);
      if (d === null || B === null) continue;
      const A = Mo(n.grid, d, B);
      if (A === null) continue;
      s.push({ key: c.key, walkerCard: c.toCard, kind: "task", text: c.text, there: A, start: a, linger: Yr });
      continue;
    }
    const b = c.fromCard === null ? null : t(c.fromCard);
    if (b === null || c.fromCard !== null && u.has(c.fromCard)) continue;
    const w = Kn(n, b), _ = Kn(n, y);
    if (w === null || _ === null) continue;
    const L = Mo(n.grid, w, _);
    L !== null && s.push({ key: c.key, walkerCard: c.fromCard, kind: "chat", text: c.text, there: L, start: a, linger: Yr });
  }
  return s;
}
function ou(e, t, n, o, a, r) {
  const s = Kn(a, n);
  if (s === null) return null;
  const l = Mo(a.grid, s, o);
  return l === null || l.length < 2 ? null : { key: e, walkerCard: t, kind: "wander", text: "", there: l, start: r, linger: Jd };
}
function au(e) {
  return Math.max(1, Math.ceil(e * Qd));
}
const na = (e, t) => e[Math.max(0, Math.min(e.length - 1, t))];
function Ps(e, t) {
  const n = e.there.length, o = (n - 1) * Cn, a = t - e.start;
  if (!Number.isFinite(a) || a < 0) return null;
  const r = { key: e.key, walkerCard: e.walkerCard, text: e.text, kind: e.kind };
  if (a <= o)
    return { ...r, cell: na(e.there, Math.floor(a / Cn)), phase: "to" };
  if (a <= o + e.linger)
    return { ...r, cell: na(e.there, n - 1), phase: "talk" };
  const s = a - o - e.linger;
  return s > o ? null : { ...r, cell: na(e.there, n - 1 - Math.floor(s / Cn)), phase: "back" };
}
function Vr(e, t) {
  const n = [], o = [];
  for (const a of e) {
    const r = Ps(a, t);
    r !== null && (o.push(a), n.push(r));
  }
  return { poses: n, live: o };
}
function ru(e) {
  const t = e.replace(/\s+/g, " ").trim();
  return t.length <= 18 ? t : t.slice(0, 18) + "…";
}
function su(e, t) {
  const n = new Set(e.before);
  return t.some((o) => !n.has(o.id) && o.cardId === e.to && o.title === e.title && (e.kind === "task" ? o.from === "user" : o.from === e.from));
}
function iu(e, t) {
  if (t <= 0) return -1;
  let n = 2166136261;
  for (let o = 0; o < e.length; o++)
    n ^= e.charCodeAt(o), n = Math.imul(n, 16777619);
  return (n >>> 0) % t;
}
function lu(e) {
  return Math.floor(e / 4);
}
function cu(e, t, n) {
  const o = [], a = (r, s) => {
    const l = Yn(n.grid, { x: Math.floor(r / n.tile), y: Math.floor(s / n.tile) }, 24);
    l !== null && o.push(l);
  };
  for (const r of t.furniture)
    (r.kind === "sofa" || r.kind === "cooler") && a(r.x + r.w / 2, r.y - 4);
  for (const r of e.publics) a(r.floor.x + r.floor.w / 2, r.floor.y + r.floor.h - 6);
  return o;
}
function du(e, t) {
  if (e.kind !== "wander") return e;
  const n = Ps(e, t);
  if (n === null || n.phase === "back") return e;
  const o = e.there.length, a = n.phase === "to" ? Math.min(o - 1, Math.floor((t - e.start) / Cn)) : o - 1;
  return { ...e, there: e.there.slice(0, a + 1), start: t - a * Cn, linger: 0 };
}
const uu = "/api/bot-runtime/uploads", fu = "/api/bot-runtime", hu = 20 * 1024 * 1024, Jr = 10, pu = "\\[附件 ([^\\]\\n]{1,160})\\]\\(upload:\\/\\/(up_[0-9a-f]{16})\\)", Ns = /^up_[0-9a-f]{16}$/, bu = /\.(png|jpe?g|webp|gif)$/i;
function qt(e, t, n) {
  const o = document.createElement(e);
  return t !== void 0 && (o.className = t), n !== void 0 && (o.textContent = n), o;
}
function _o(e, t, n, o) {
  const a = qt("button", t, e);
  return a.type = "button", o !== void 0 && a.setAttribute("aria-label", o), a.addEventListener("click", n), a;
}
function mu(e) {
  const t = String(e ?? "").replace(/[\]()\r\n\u2028\u2029]/g, " ").replace(/\s+/g, " ").trim();
  let n = "", o = 0;
  for (const a of t) {
    if (o + a.length > 160) break;
    n += a, o += a.length;
  }
  return n === "" ? "附件" : n;
}
function gu(e, t) {
  if (!Ns.test(t)) throw new Error("附件编号不合法");
  return `[附件 ${mu(e)}](upload://${t})`;
}
function yu(e, t) {
  if (t.length === 0) return e;
  const n = t.map((a) => gu(a.name, a.id)).join(`
`), o = e.replace(/\s+$/, "");
  return o === "" ? n : `${o}
${n}`;
}
function ka(e) {
  const t = new RegExp(pu, "g"), n = [];
  let o = "", a = 0, r;
  for (; (r = t.exec(e)) !== null; )
    o += e.slice(a, r.index), n.push({ name: r[1] ?? "附件", id: r[2] ?? "" }), a = t.lastIndex;
  return n.length === 0 ? { text: e, refs: n } : (o += e.slice(a), { text: o.replace(/\n{3,}/g, `

`).trim(), refs: n });
}
function Zr(e) {
  const t = Number.isFinite(e) && e > 0 ? e : 0, n = (o) => String(Math.round(o * 10) / 10);
  return t < 1024 ? `${Math.round(t)} B` : t < 1024 * 1024 ? `${n(t / 1024)} KB` : `${n(t / (1024 * 1024))} MB`;
}
function vu(e) {
  return bu.test(e);
}
function bo(e) {
  return typeof e == "object" && e !== null;
}
function wu(e) {
  const t = bo(e) ? e : {};
  if (t.ok === !1) {
    const r = t.error, s = bo(r) ? r.message : r;
    throw new Error(typeof s == "string" && s !== "" ? s : "上传失败");
  }
  const n = t.data, o = bo(n) ? n : t, a = typeof o.id == "string" ? o.id : "";
  if (!Ns.test(a)) throw new Error("上传返回的编号不合法");
  return { id: a, name: typeof o.name == "string" ? o.name : "" };
}
function Bs(e) {
  const t = bo(e) ? e.status : void 0;
  if (t === 404) return "接口尚未就绪（HTTP 404）";
  if (t === 413) return "文件超过 20 MB（HTTP 413）";
  const n = e instanceof Error ? e.message : "";
  return typeof t == "number" ? `HTTP ${t}${n ? "：" + n : ""}` : n || "请求失败";
}
function xu(e) {
  return `上传失败：${Bs(e)}`;
}
function ku(e) {
  return new Promise((t, n) => {
    const o = new FileReader();
    o.onload = () => {
      const a = String(o.result ?? ""), r = a.indexOf(",");
      t(r >= 0 ? a.slice(r + 1) : "");
    }, o.onerror = () => n(o.error ?? new Error("读取失败")), o.readAsDataURL(e);
  });
}
async function Ds(e) {
  const t = globalThis, n = {}, o = t.authKey, a = typeof o == "function" ? o() : null;
  typeof a == "string" && a !== "" && (n.Authorization = `Bearer ${a}`);
  const r = typeof location < "u" && /^https?:$/.test(location.protocol) ? "" : "http://127.0.0.1:8200", s = await fetch(`${r}${fu}${e}`, { headers: n });
  if (!s.ok) throw Object.assign(new Error(`HTTP ${s.status}`), { status: s.status });
  return s.blob();
}
const oa = /* @__PURE__ */ new Map();
function Mu(e) {
  const t = oa.get(e);
  if (t !== void 0) return t;
  const n = Ds(`/uploads/${encodeURIComponent(e)}`).then((o) => URL.createObjectURL(o));
  return n.catch(() => {
    oa.delete(e);
  }), oa.set(e, n), n;
}
class aa {
  items = [];
  seq = 0;
  warn = "";
  host = null;
  hook = null;
  write;
  constructor(t) {
    this.write = t;
  }
  /** True while a file is still uploading: the send button waits for it. */
  get uploading() {
    return this.items.some((t) => t.state === "uploading");
  }
  get count() {
    return this.items.length;
  }
  /** Adds picked, pasted or dropped files. Over-size files and files past the limit are refused with a note. */
  add(t) {
    const n = [];
    for (const o of t) {
      const a = o.name || "文件";
      if (this.items.length >= Jr) {
        n.push(`每条消息最多 ${Jr} 个文件，多余的未添加。`);
        break;
      }
      if (o.size > hu) {
        n.push(`“${a}”超过 20 MB，未上传。`);
        continue;
      }
      const r = { key: ++this.seq, name: a, size: o.size, file: o, state: "uploading", id: "", err: "" };
      this.items.push(r), this.send(r);
    }
    this.warn = n.join(`
`), this.notify();
  }
  /** Shows a note in the tray without changing the files (for example "uploading, wait"). */
  flash(t) {
    this.warn = t, this.paint();
  }
  /** The text with the finished files' markers appended. `items` are the files it carries: drop them after a success. */
  compose(t) {
    const n = this.items.filter((o) => o.state === "done");
    return { text: yu(t, n), items: n };
  }
  drop(t) {
    this.items = this.items.filter((n) => !t.includes(n)), this.warn = "", this.notify();
  }
  remove(t) {
    this.items = this.items.filter((n) => n !== t), this.warn = "", this.notify();
  }
  retry(t) {
    t.state === "error" && t.file !== null && this.send(t);
  }
  /** Binds the strip to a composer: the strip is redrawn from the current files on every change. */
  mount(t, n) {
    this.host = t, this.hook = n, this.paint();
  }
  async send(t) {
    const n = t.file;
    if (n !== null) {
      t.state = "uploading", t.err = "", this.notify();
      try {
        const o = await ku(n), a = await this.write(uu, { method: "POST", body: { name: t.name, mime: n.type || "application/octet-stream", data: o } });
        if (!this.items.includes(t)) return;
        t.id = wu(a).id, t.state = "done", t.file = null;
      } catch (o) {
        if (!this.items.includes(t)) return;
        t.state = "error", t.err = xu(o);
      }
      this.notify();
    }
  }
  notify() {
    this.paint(), this.hook !== null && this.hook();
  }
  paint() {
    const t = this.host;
    if (t === null) return;
    const n = [];
    this.warn !== "" && n.push(qt("small", "bo-att-note", this.warn));
    for (const o of this.items) n.push(this.card(o));
    t.replaceChildren(...n), t.hidden = this.items.length === 0 && this.warn === "";
  }
  card(t) {
    const n = qt("span", t.state === "error" ? "bo-att-card bo-att-bad" : "bo-att-card"), o = t.state === "uploading" ? `上传中 · ${Zr(t.size)}` : t.state === "error" ? t.err : Zr(t.size);
    return n.append(qt("b", "bo-att-n", t.name), qt("small", "bo-att-s", o)), t.state === "error" && t.file !== null && n.append(_o("重试", "bo-att-act", () => this.retry(t))), n.append(_o("×", "bo-att-act", () => this.remove(t), `移除附件 ${t.name}`)), n;
  }
}
function ra(e) {
  const t = qt("span", "bo-att-pick"), n = qt("input");
  n.type = "file", n.multiple = !0, n.hidden = !0;
  const o = _o("附件", "bo-btn bo-att-btn", () => n.click());
  return o.title = "选择任意文件（可多选，每个 ≤ 20 MB）", n.addEventListener("change", () => {
    e.add(Array.from(n.files ?? [])), n.value = "";
  }), t.append(o, n), t;
}
function sa() {
  return qt("div", "bo-att-strip");
}
function ia(e, t) {
  e.addEventListener("paste", (n) => {
    const o = n.clipboardData !== null ? Array.from(n.clipboardData.items) : [], a = [];
    let r = !1;
    for (const l of o)
      if (l.kind === "string" && l.type === "text/plain" && (r = !0), l.kind === "file") {
        const u = l.getAsFile();
        u !== null && a.push(u);
      }
    if (a.length === 0) return;
    const s = a.some((l) => /^image\//.test(l.type));
    (!r || !s) && n.preventDefault(), t.add(a);
  });
}
function la(e, t) {
  const n = (o) => Array.from(o.dataTransfer?.types ?? []).includes("Files");
  e.addEventListener("dragover", (o) => {
    n(o) && (o.preventDefault(), e.classList.add("bo-drop"));
  }), e.addEventListener("dragleave", (o) => {
    e.contains(o.relatedTarget) || e.classList.remove("bo-drop");
  }), e.addEventListener("drop", (o) => {
    e.classList.remove("bo-drop"), n(o) && (o.preventDefault(), t.add(Array.from(o.dataTransfer?.files ?? [])));
  });
}
async function _u(e, t) {
  t.disabled = !0;
  try {
    const n = await Ds(`/uploads/${encodeURIComponent(e.id)}`), o = URL.createObjectURL(n), a = qt("a");
    a.href = o, a.download = e.name, document.body.append(a), a.click(), a.remove(), window.setTimeout(() => URL.revokeObjectURL(o), 4e3);
  } catch (n) {
    t.textContent = `📎 ${e.name}（下载失败：${Bs(n)}）`;
  } finally {
    t.disabled = !1;
  }
}
function Su(e) {
  if (vu(e.name)) {
    const n = qt("a", "bo-att-img");
    n.target = "_blank", n.rel = "noopener", n.title = e.name;
    const o = qt("img");
    return o.alt = e.name, o.loading = "lazy", n.append(o, qt("small", "bo-att-s", e.name)), Mu(e.id).then(
      (a) => {
        o.src = a, n.href = a;
      },
      () => {
        n.replaceChildren(qt("small", "bo-att-s", `📎 ${e.name}（图片加载失败）`));
      }
    ), n;
  }
  const t = _o(`📎 ${e.name}`, "bo-att-file", () => {
    _u(e, t);
  });
  return t.title = `下载 ${e.name}`, t;
}
function Qr(e, t, n = 1 / 0) {
  const o = ka(e), a = o.text.length > n ? o.text.slice(0, n) : o.text, r = [];
  if ((a !== "" || o.refs.length === 0) && r.push(qt("div", t, a)), o.refs.length > 0) {
    const s = qt("div", "bo-att-row");
    for (const l of o.refs) s.append(Su(l));
    r.push(s);
  }
  return r;
}
const ca = 56, Tu = 132, Iu = 220, Cu = 260, Au = 1e3, Wn = 8, da = 2, Eu = 14, ts = 3, Lu = "#14181f", $u = { billiard: "台球厅", study: "学习室" }, es = { active: "工作中", paused: "已暂停", revoked: "已撤销", unknown: "状态未知" }, Ru = (e) => typeof globalThis.requestAnimationFrame == "function" ? globalThis.requestAnimationFrame(e) : setTimeout(() => e(Date.now()), 33), Pu = (e) => {
  typeof globalThis.cancelAnimationFrame == "function" ? globalThis.cancelAnimationFrame(e) : clearTimeout(e);
};
function Ma(e) {
  if (e === null) return "—";
  const t = new Date(e);
  if (!Number.isFinite(t.getTime())) return "—";
  const n = (o) => String(o).padStart(2, "0");
  return `${n(t.getHours())}:${n(t.getMinutes())}:${n(t.getSeconds())}`;
}
function _n(e) {
  if (e === null) return "—";
  const t = new Date(e);
  if (!Number.isFinite(t.getTime())) return "—";
  const n = (o) => String(o).padStart(2, "0");
  return `${n(t.getMonth() + 1)}-${n(t.getDate())} ${Ma(e)}`;
}
function Nu() {
  try {
    return globalThis.localStorage?.getItem(Ls) ?? null;
  } catch {
    return null;
  }
}
function ns(e) {
  try {
    globalThis.localStorage?.setItem(Ls, e);
  } catch {
  }
}
function Bu(e) {
  const t = typeof e == "object" && e !== null ? e.status : void 0;
  return typeof t == "number" ? t : null;
}
const Du = 6e3, Fu = 4e3;
function ju(e, t, n = {}) {
  const o = document, a = new ba(t), r = t, s = (i, f) => r(i, f), l = new aa(s), u = new aa(s), c = new aa(s), y = n.requestFrame ?? Ru, b = n.cancelFrame ?? Pu, w = n.isVisible ?? (() => !o.hidden), _ = Math.max(1, n.dpr ?? (typeof globalThis.devicePixelRatio == "number" ? globalThis.devicePixelRatio : 1)), L = n.clock ?? (() => /* @__PURE__ */ new Date());
  if (o.getElementById(Tr) === null) {
    const i = o.createElement("style");
    i.setAttribute("id", Tr), i.textContent = Jl, (o.head ?? e).append(i);
  }
  const d = (i, f, p) => {
    const h = o.createElement(i);
    return f !== void 0 && (h.className = f), p !== void 0 && (h.textContent = p), h;
  }, B = d("div", "bo-root"), A = d("canvas", "bo-canvas"), D = d("div"), P = d("canvas", "bo-over"), W = d("div", "bo-top"), X = d("div", "bo-brand");
  X.append(d("b", void 0, "团队办公室"), d("small", void 0, "MEMORY GATEWAY · 只读"));
  const st = d("div", "bo-chips"), j = d("div", "bo-spacer"), ut = d("div", "bo-modes"), mt = d("button", "bo-btn", "← 全景");
  mt.setAttribute("type", "button");
  const St = d("button", "bo-btn", "办公室"), ft = d("button", "bo-btn", "部门"), gt = d("button", "bo-btn", "人员"), Rt = d("button", "bo-btn", "星环"), oe = d("button", "bo-btn", "任务看板");
  for (const i of [St, ft, gt, Rt, oe]) i.setAttribute("type", "button");
  ut.append(St, ft, gt, d("span", "bo-sep"), Rt, oe);
  const Et = d("span", "bo-clock", "--:--:--");
  W.append(X, st, j, mt, ut, Et);
  const Pt = d("div", "bo-left"), Nt = d("div", "bo-right"), Lt = d("div", "bo-bottom"), Gt = d("div", "bo-people"), Ce = d("div", "bo-board"), pe = d("div", "bo-side"), un = d("div", "bo-modal"), ze = d("div", "bo-detail"), be = d("div", "bo-status"), Ae = d("div", "bo-banner");
  B.append(A, D, P, W, Pt, Nt, Lt, Gt, Ce, pe, un, ze, be, Ae), e.replaceChildren(B);
  let Z = !1, q = null, ae = "loading", fn = null, tn = !1, je = null, z = null, Ee = "", en = 1, hn = null, Ln = [], Bt = /* @__PURE__ */ new Map(), Yt = /* @__PURE__ */ new Map(), tt = "overview", Vt = null, Kt = null, re = null, Dt = !1, zt = !1, dt = [], se = !1, Xe = null, pn = Nu(), Le = null, me = null, It = null, Ue = null;
  const nn = { title: "", body: "", priority: "normal", due: "", teams: [], card: "", reviewer: "" }, Ct = { text: "", caret: 0 };
  let $n = null, ge = null, Rn = !1, on = !1, yt = null, Xt = 0, He = "", ye = null, $e = null, Ye = !1, ve = null, qe = null, jt = null, Re = null, We = null, we = 0, xe = 0, $t = null, Ft = null, Pe = { vx: 0, vy: ca, vw: 1, vh: 1 }, Pn = -1, bn = -1, an = "";
  const x = /* @__PURE__ */ new Map();
  let S = null, C = null, at = /* @__PURE__ */ new Map(), Y = null, ie = !1, nt = null;
  const K = new Uc();
  let Ot = null, Ut = /* @__PURE__ */ new Map(), V = "";
  const rn = /* @__PURE__ */ new Map();
  let Tt = null, Ve = !1, Nn = "", Bn = /* @__PURE__ */ new Map(), Ge = /* @__PURE__ */ new Map(), le = null, Ca = "", ot = [], Jt = null, ce = !1;
  const it = { title: "", body: "", priority: "normal", due: "", to: "", text: "" };
  let Ke = [], Fs = 0;
  const Jn = /* @__PURE__ */ new Set(), $o = /* @__PURE__ */ new Map();
  let Aa = -1 / 0;
  const mn = new Float64Array(300);
  let Dn = 0;
  function Ea() {
    const i = e.getBoundingClientRect(), f = Math.max(1, Math.floor(i.width)), p = Math.max(1, Math.floor(i.height)), h = f >= Au, g = h ? Iu : 0, m = h ? Cu : 0;
    Pe = { vx: g, vy: ca, vw: Math.max(1, f - g - m), vh: Math.max(1, p - ca - Tu), wide: h }, B.className = h ? "bo-root" : "bo-root bo-narrow";
    const v = Pe.vw, k = Pe.vh;
    for (const H of [A, P, Gt])
      H.style.left = `${Pe.vx}px`, H.style.top = `${Pe.vy}px`, H.style.width = `${v}px`, H.style.height = `${k}px`;
    const $ = Math.max(1, Math.round(v * _)), F = Math.max(1, Math.round(k * _));
    ($ !== Pn || F !== bn) && (A.width = $, A.height = F, P.width = $, P.height = F, Pn = $, bn = F), q !== null && ($a(q), Pa());
  }
  function gn() {
    return A.width;
  }
  function yn() {
    return A.height;
  }
  function Ro() {
    return z === null || qe === null ? null : z.rooms.find((i) => i.teamId === qe) ?? null;
  }
  function Os(i) {
    return Math.min(Wn, da);
  }
  function sn() {
    return z === null ? 1 : We !== null ? Math.min(Wn, Math.max(po, We)) : (tt === "team" ? Ro() : null) !== null ? Os() : en;
  }
  function La(i) {
    if (z === null) return { ox: 0, oy: 0 };
    const f = tt === "team" ? Ro() : null;
    if (f !== null) {
      const p = f.rect.x + f.rect.w / 2, h = f.rect.y + f.rect.h / 2;
      return { ox: Math.round(gn() / 2 - p * i), oy: Math.round(yn() / 2 - h * i) };
    }
    return { ox: Math.floor((gn() - z.width * i) / 2), oy: Math.floor((yn() - z.height * i) / 2) };
  }
  function Fn(i) {
    if (z === null) return { ox: 0, oy: 0 };
    const f = La(i), p = (m, v, k, $) => v <= k ? $ : Math.min(0, Math.max(k - v, m)), h = z.width * i, g = z.height * i;
    return {
      ox: p(f.ox + we, h, gn(), f.ox),
      oy: p(f.oy + xe, g, yn(), f.oy)
    };
  }
  function vn(i) {
    const f = A.getBoundingClientRect();
    return { x: Math.round((i.clientX - f.left) * _), y: Math.round((i.clientY - f.top) * _) };
  }
  function On(i, f) {
    if (z === null) return null;
    const p = sn(), h = Fn(p), g = (i - h.ox) / p, m = (f - h.oy) / p;
    for (const v of z.rooms)
      for (const k of v.seats)
        if (g >= k.x && g < k.x + he && m >= k.y - 6 && m < k.y + Te) return { kind: "seat", id: k.cardId };
    if (tt === "overview")
      for (const v of z.rooms) {
        const k = v.rect;
        if (g >= k.x && g < k.x + k.w && m >= k.y && m < k.y + k.h) return { kind: "room", id: v.teamId };
      }
    return null;
  }
  function $a(i) {
    const f = i.rooms.map((E) => ({ teamId: E.teamId, cardIds: E.seats.map((R) => R.cardId) })), p = Math.round(Eu * _), h = Math.max(1, gn() - 2 * p), g = Math.max(1, yn() - 2 * p), m = f.reduce((E, R) => Math.max(E, R.cardIds.length), 0), v = cc(f.length, m, h / da, g / da), k = Cr(f, { width: 0, height: 0 }, v);
    en = dc(h, g, k.width, k.height, Wn);
    const $ = Math.floor(h / en), F = Math.floor(g / en), H = new Map(i.rooms.map((E) => [E.teamId, E.name])), U = `${f.map((E) => `${E.teamId}:${E.cardIds.join(",")}#${H.get(E.teamId) ?? ""}`).join("|")}@${$}x${F}/c${v}`;
    if (U !== Ee || z === null) {
      z = Cr(f, { width: $, height: F }, v), Ee = U, Ln = z.rooms.map((R) => ({ teamId: R.teamId, hue: ya(R.teamId), name: H.get(R.teamId) ?? null }));
      const E = o.createElement("canvas");
      Xc(E, z, Ln), hn = E, zs();
    }
    Bt = new Map(i.seats.map((E) => [E.cardId, E])), Yt = new Map(i.rooms.map((E) => [E.teamId, E]));
    const G = z;
    G !== null && (Ge = new Map(G.rooms.flatMap((E) => E.seats.map((R) => [R.cardId, R]))), (Ca !== Ee || le === null) && (le = eu(G, [...Ge.values()]), Ca = Ee));
  }
  async function Ra(i) {
    if (Z || tn) return;
    tn = !0;
    const f = new AbortController();
    je = f;
    try {
      i && a.markAutoTick();
      const p = await a.listAllBots(f.signal);
      if (Z) return;
      if (!p.ok) {
        fn = p.failure.message, ae = "error", Ga(), Ka();
        return;
      }
      const h = p.data, g = [];
      for (const v of h.bots) {
        const k = await a.getBot(v.identity_card_id, f.signal);
        if (Z) return;
        k.ok && g.push(k.data);
      }
      if (Z) return;
      const m = gc({
        teams: a.loadedTeams().map((v) => ({ id: v.id, name: v.name })),
        bots: g,
        activeRuns: h.totals.active_runs,
        gateway: h.gateway === void 0 ? null : { memoryTotal: h.gateway.memoryTotal, keyTotal: h.gateway.keyTotal },
        degraded: h.degraded ?? []
      });
      if (q = m, $a(m), await wn(f.signal), Z) return;
      ae = "ready", fn = null, Do();
    } finally {
      a.clearAutoTick(), tn = !1, je === f && (je = null);
    }
  }
  function zs() {
    for (const i of x.values()) i.textContent = "";
    if (x.clear(), z !== null) {
      for (const i of [...z.rooms, ...z.publics]) {
        const f = d("div", "bo-plate");
        f.style.visibility = "hidden", D.append(f), x.set(i.teamId, f);
      }
      S === null && (S = d("div", "bo-plate"), S.style.visibility = "hidden", D.append(S)), an = "";
    }
  }
  function js(i, f) {
    if (z === null) return;
    const p = `${i}:${f.ox}:${f.oy}:${_}`;
    if (p === an) return;
    an = p;
    const h = i / _, g = (m, v) => {
      m.style.visibility = "visible", m.style.left = `${Pe.vx + f.ox / _ + (v.x + ee) * h}px`, m.style.top = `${Pe.vy + f.oy / _ + (v.y + 3) * h}px`, m.style.width = `${(v.w - 2 * ee) * h}px`, m.style.height = `${Math.max(30, (_t - 8) * h)}px`;
    };
    for (const m of [...z.rooms, ...z.publics]) {
      const v = x.get(m.teamId);
      v !== void 0 && g(v, m.rect);
    }
    S !== null && g(S, z.chief);
  }
  function Pa() {
    if (!(q === null || z === null)) {
      for (const i of z.publics) {
        const f = x.get(i.teamId);
        f !== void 0 && f.replaceChildren(d("div", "bo-plate-n", $u[i.kind === "study" ? "study" : "billiard"]), d("div", "bo-plate-s", "公共房间"));
      }
      for (const i of z.rooms) {
        const f = x.get(i.teamId), p = Yt.get(i.teamId);
        f === void 0 || p === void 0 || f.replaceChildren(
          d("div", "bo-plate-n", p.name ?? "未命名团队"),
          d("div", "bo-plate-s", `${p.seats.length} 人 · 在飞 ${Mt(p.inFlight)} · 记忆 ${Mt(p.memoryCount)}`)
        );
      }
      S !== null && S.replaceChildren(
        d("div", "bo-plate-n", "总控室"),
        d("div", "bo-plate-s", `中枢 · 在飞 ${Mt(q.totals.inFlight)} · 记忆 ${Mt(q.totals.memoryTotal)}`)
      );
    }
  }
  function Us() {
    if (q === null) return;
    const i = q.totals, f = [
      ["Bot", String(i.bots), ""],
      ["团队", String(i.teams), ""],
      ["在飞", Mt(i.inFlight), "bo-ai"],
      ["记忆", Mt(i.memoryTotal), ""],
      ["Key", Mt(i.keyTotal), "bo-hi"]
    ];
    st.replaceChildren(
      ...f.map(([p, h, g]) => {
        const m = d("span", g === "" ? "bo-chip" : `bo-chip ${g}`);
        return m.append(d("span", void 0, p), d("b", void 0, h)), m;
      })
    );
  }
  function ke(i, f, p = "") {
    const h = d("div", "bo-metric");
    return h.append(d("span", void 0, i), d("b", p === "" ? void 0 : p, f)), h;
  }
  function Hs() {
    if (q === null) {
      Pt.replaceChildren();
      return;
    }
    const i = [];
    if (tt === "team" && Ro() !== null) {
      const f = Yt.get(qe ?? "");
      if (f !== void 0) {
        const p = d("h2", "bo-h", f.name ?? "未命名团队");
        p.append(d("em", void 0, "DEPARTMENT")), i.push(p);
        const h = f.seats.find((k) => k.isLead === !0);
        i.push(ke("队长", h?.name ?? "—")), i.push(ke("人数", String(f.seats.length))), i.push(ke("在飞", Mt(f.inFlight), "bo-ai")), i.push(ke("记忆数", Mt(f.memoryCount))), i.push(ke("Key 数", Mt(f.keyCount))), i.push(ke("最近活动", _n(f.lastActivityAt)));
        const g = d("button", "bo-btn", "派任务 · 只读");
        g.setAttribute("type", "button"), g.disabled = !0;
        const m = d("button", "bo-btn", "管成员 · 只读");
        m.setAttribute("type", "button"), m.disabled = !0;
        const v = d("div");
        v.style.marginTop = "12px", v.style.display = "flex", v.style.flexDirection = "column", v.style.gap = "6px", v.append(g, m), i.push(v), i.push(d("p", "bo-note", "本期只读：派任务、管成员等写操作未接入。"));
      }
    } else {
      const f = d("h2", "bo-h", "总览");
      f.append(d("em", void 0, "OVERVIEW")), i.push(f), i.push(ke("在飞会话", Mt(q.totals.inFlight), "bo-ai")), i.push(ke("记忆数", Mt(q.totals.memoryTotal))), i.push(ke("Key 数", Mt(q.totals.keyTotal))), i.push(ke("团队", String(q.totals.teams))), i.push(ke("身份卡", String(q.totals.bots)));
    }
    q.degraded.length > 0 && i.push(d("p", "bo-note bo-warn", `未取得：${q.degraded.join("、")}（对应数字显示为 —）`)), i.push(d("p", "bo-note", "数据来自记忆网关的只读 GET，每 10 秒刷新。没有的数字显示为 —。")), Pt.replaceChildren(...i);
  }
  function qs(i) {
    const f = d("li");
    f.append(d("span", "bo-t", Ma(i.at)), d("span", "bo-n", i.cardName));
    const p = i.state === "成功" ? "bo-ok" : i.state === "失败" ? "bo-bad" : "", h = `${i.tool} · ${i.state}${i.teamName !== null ? ` · ${i.teamName}` : ""}`, g = d("span", p === "" ? "bo-x" : `bo-x ${p}`, h);
    return f.append(g), f;
  }
  function Ws() {
    if (q === null) {
      Nt.replaceChildren();
      return;
    }
    const i = d("h2", "bo-h", "动态");
    i.append(d("em", void 0, "TOOL CALLS"));
    const f = [i], p = q.seats.some((h) => h.recentAvailable);
    if (q.events.length > 0) {
      const h = d("ul", "bo-events");
      h.append(...q.events.map(qs)), f.push(h);
    } else p ? f.push(d("p", "bo-note", "网关窗口内暂无工具调用记录。")) : f.push(d("p", "bo-note bo-warn", "实时调用源未取得，无法判断近期是否有调用。"));
    Nt.replaceChildren(...f);
  }
  function Gs() {
    if (q === null) {
      Lt.replaceChildren();
      return;
    }
    const i = q.rooms.map((f) => {
      const p = d("button", tt === "team" && qe === f.teamId ? "bo-card bo-sel" : "bo-card");
      p.setAttribute("type", "button");
      const h = d("div", "bo-card-h");
      h.append(d("b", void 0, f.name ?? "未命名团队"), d("span", void 0, `${f.seats.length} 人`));
      const g = f.seats.find(($) => $.isLead === !0), m = d("div", "bo-card-s", `队长 ${g?.name ?? "—"}`), v = d("div", "bo-card-s");
      v.append(document.createTextNode("在飞 "), d("b", void 0, Mt(f.inFlight)), document.createTextNode(` · 记忆 ${Mt(f.memoryCount)} · Key ${Mt(f.keyCount)}`));
      const k = d("div", "bo-card-s", `最近 ${_n(f.lastActivityAt)}`);
      return p.append(h, m, v, k), p.addEventListener("click", () => Xa(f.teamId)), p;
    });
    Lt.replaceChildren(...i);
  }
  function Ks(i) {
    const f = d("button", "bo-row");
    f.setAttribute("type", "button");
    const p = i.state === "active" ? "#5fe3a1" : i.state === "paused" ? "#ffb340" : i.state === "revoked" ? "#4a4a4f" : "#7d7163", h = d("span");
    h.className = "bo-dot", h.style.background = p;
    const g = d("span");
    return g.append(h, document.createTextNode(i.name)), f.append(
      g,
      d("span", void 0, i.teamName ?? "—"),
      d("span", void 0, es[i.state]),
      d("span", void 0, Mt(i.active)),
      d("span", void 0, _n(i.lastActivityAt))
    ), f.addEventListener("click", () => Ya(i.cardId)), f;
  }
  function Xs() {
    const i = d("div", "bo-row bo-head");
    i.append(d("span", void 0, "成员"), d("span", void 0, "团队"), d("span", void 0, "状态"), d("span", void 0, "在飞"), d("span", void 0, "最近活动"));
    const p = (q === null ? [] : [...q.seats].sort((h, g) => (h.teamName ?? "").localeCompare(g.teamName ?? "") || h.name.localeCompare(g.name))).map(Ks);
    Gt.replaceChildren(i, ...p), p.length === 0 && Gt.append(d("p", "bo-note", ae === "ready" ? "暂无身份卡。" : "正在读取…"));
  }
  const Zt = (i, f) => {
    const p = d("label", "bo-field");
    return p.append(d("span", void 0, i), f), p;
  };
  function Ys(i) {
    mn[Dn % mn.length] = i, Dn += 1;
  }
  function Vs() {
    const i = Math.min(Dn, mn.length), f = Array.from(mn.subarray(0, i)).sort((g, m) => g - m), p = (g) => f.length === 0 ? 0 : f[Math.min(f.length - 1, Math.floor(g * f.length))], h = i === 0 ? 0 : mn[(Dn - 1) % mn.length];
    return {
      frames: Dn,
      window: i,
      avgMs: i === 0 ? 0 : f.reduce((g, m) => g + m, 0) / i,
      p95Ms: p(0.95),
      maxMs: f.length === 0 ? 0 : f[f.length - 1],
      lastMs: h
    };
  }
  function Js() {
    const i = sn(), f = Fn(i), p = A.getBoundingClientRect(), h = [];
    if (z !== null)
      for (const g of z.rooms)
        for (const m of g.seats) {
          const v = f.ox + (m.x + he / 2) * i, k = f.oy + (m.y + Te / 2) * i;
          h.push({ cardId: m.cardId, cx: p.left + v / _, cy: p.top + k / _ });
        }
    return {
      seats: h,
      mode: tt,
      zoom: sn(),
      panX: we,
      panY: xe,
      plans: ot.length,
      acts: [...at.entries()].map(([g, m]) => ({ cardId: g, kind: m.kind, origin: m.origin })),
      wanderers: ot.filter((g) => g.kind === "wander").length,
      provisional: Ke.length,
      selected: jt,
      assembly: Ot?.roomId ?? null,
      assemblyWalkers: ot.filter((g) => g.kind === "assembly").length
    };
  }
  function Zs(i, f, p, h, g) {
    const m = { tmpId: `opt-${++Fs}`, kind: i, from: f, to: p, title: h, body: g, before: (Tt ?? []).map((k) => k.id) };
    Ke = [...Ke, m];
    const v = { key: m.tmpId, kind: i, fromCard: f, toCard: p, text: h };
    if (z !== null && le !== null) {
      const k = ea([v], ($) => Ge.get($) ?? null, le, z, Number.NaN, ot);
      k.length > 0 && (ot = [...ot, ...k], Jn.add(ta(v)));
    }
    return m;
  }
  function Na(i) {
    Ke = Ke.filter((f) => f.tmpId !== i.tmpId), ot = ot.filter((f) => f.key !== i.tmpId), Jn.delete(ta({ kind: i.kind, fromCard: i.from, toCard: i.to, text: i.title }));
  }
  function Qs(i) {
    Ke = Ke.filter((f) => f.tmpId !== i.tmpId);
  }
  async function wn(i) {
    let f;
    try {
      f = await t(Ie, { signal: i });
    } catch {
      return !Z && !i.aborted && (Ve = !0), !1;
    }
    if (Z) return !1;
    const p = vd(f);
    if (p === null)
      return Ve = !0, !1;
    if (await ri(i), Z) return !1;
    const h = Date.now(), g = tu(Tt, p, h).filter((v) => {
      const k = ta(v);
      return Jn.has(k) ? (Jn.delete(k), !1) : !0;
    });
    if (Tt = p, Ve = !1, Bn = wd(p), tt === "board" && Bo() !== He && xt(), g.length > 0 && z !== null && le !== null) {
      const v = Vr(ot, h).live;
      ot = [...v, ...ea(g, (k) => Ge.get(k) ?? null, le, z, Number.NaN, v)];
    }
    const m = JSON.stringify(p.map((v) => [v.id, v.status, v.cancelled, v.comments.length]));
    return m !== Nn && (Nn = m, ue()), Qt(), !0;
  }
  async function Ba(i, f, p, h, g, m, v, k) {
    if (ce || Z) return;
    ce = !0, Jt = "提交中…";
    const $ = Zs(i, f, p, h, g);
    ue();
    try {
      await m();
      const F = await wn(new AbortController().signal);
      F && Tt !== null && su({ before: $.before, kind: i, from: f, to: p, title: h }, Tt) ? (Qs($), Jt = v, k()) : (Na($), Jt = F ? "服务器上没有读到这条记录，已撤回显示。" : "已提交，但回读失败，已撤回显示；请稍后刷新确认。");
    } catch (F) {
      Na($), Jt = F instanceof Error ? F.message : "提交失败";
    }
    ce = !1, ue();
  }
  async function Zn(i, f) {
    if (!(ce || Z)) {
      ce = !0, Jt = "提交中…", ue();
      try {
        await i(), Jt = f;
      } catch (p) {
        Jt = p instanceof Error ? p.message : "提交失败";
      } finally {
        ce = !1;
      }
      await wn(new AbortController().signal), ue();
    }
  }
  const vt = (i, f, p = !1) => {
    const h = d("button", "bo-btn", i);
    return h.setAttribute("type", "button"), h.disabled = p || ce, h.addEventListener("click", f), h;
  };
  function ti(i) {
    if (z === null || le === null) return;
    const f = le, p = Ot, h = p === null ? "" : `${p.roomId}|${p.cards.join(",")}|${Ee}`;
    if (h !== V && (V = h, Ut = /* @__PURE__ */ new Map(), p !== null)) {
      const m = Wc(p.cards.length, z.chiefFloor, f.tile);
      p.cards.forEach((v, k) => {
        const $ = m[k];
        $ !== void 0 && Ut.set(v, $);
      });
    }
    if (ot = ot.flatMap((m) => {
      if (m.kind !== "assembly" || m.linger !== Number.POSITIVE_INFINITY) return [m];
      const v = Ut.get(m.walkerCard), k = m.there[m.there.length - 1];
      if (p !== null && m.key === Dr(p.roomId, m.walkerCard) && v !== void 0 && k !== void 0 && v.x === k.x && v.y === k.y) return [m];
      if (Number.isNaN(m.start)) return [];
      const F = (m.there.length - 1) * Cn;
      return [{ ...m, linger: Math.max(0, i - m.start - F) }];
    }), p === null) return;
    const g = new Set(ot.map((m) => m.walkerCard));
    for (const [m, v] of Ut) {
      if (g.has(m)) continue;
      const k = rn.get(m);
      if (k !== void 0 && i < k) continue;
      const $ = Ge.get(m);
      if ($ === void 0) continue;
      const F = Kn(f, $), H = F === null ? null : Mo(f.grid, F, v);
      if (H === null) {
        rn.set(m, i + 2e3);
        continue;
      }
      ot = [...ot, { key: Dr(p.roomId, m), walkerCard: m, kind: "assembly", text: "", there: H, start: Number.NaN, linger: Number.POSITIVE_INFINITY }];
    }
  }
  function Da(i) {
    const f = Bt.get(i);
    return f !== void 0 && f.active === 0 && !at.has(i);
  }
  function ei(i) {
    if (z === null || le === null || i - Aa < 1500) return;
    Aa = i;
    const f = le, p = au(Ge.size);
    if (ot.filter((F) => F.kind === "wander").length >= p || Math.random() < 0.5) return;
    const h = new Set(ot.map((F) => F.walkerCard)), g = [];
    for (const F of z.rooms)
      if (!(ot.filter((U) => U.kind === "wander" && F.seats.some((G) => G.cardId === U.walkerCard)).length >= lu(F.seats.length)))
        for (const U of F.seats) {
          const G = Bt.get(U.cardId);
          if (G === void 0 || G.state !== "active" || h.has(U.cardId) || !Da(U.cardId)) continue;
          const E = $o.get(U.cardId);
          E === void 0 ? $o.set(U.cardId, i + Math.random() * 45e3) : E <= i && g.push({ room: F, seat: U });
        }
    if (g.length === 0) return;
    const m = g[Math.floor(Math.random() * g.length)];
    if (m === void 0) return;
    $o.set(m.seat.cardId, i + 2e4 + Math.random() * 4e4);
    const v = cu(z, m.room, f), k = v[iu(`${m.seat.cardId}|${Math.floor(i / 6e4)}`, v.length)];
    if (k === void 0) return;
    const $ = ou(`wander-${m.seat.cardId}-${i}`, m.seat.cardId, m.seat, k, f, i);
    $ !== null && (ot = [...ot, $]);
  }
  function Qn() {
    return tt === "people" || tt === "board";
  }
  function zn(i) {
    return Bt.get(i)?.name ?? i;
  }
  async function de(i, f) {
    if (Dt || Z) return !1;
    Dt = !0, re = "提交中…", xt();
    let p = !1;
    try {
      await i(), re = f, p = !0;
    } catch (h) {
      re = h instanceof Error ? h.message : "提交失败";
    }
    return Dt = !1, await wn(new AbortController().signal), xt(), p;
  }
  function Po(i) {
    i !== Kt && (Ct.text = "", Ct.caret = 0), Kt = i, re = null, xt(), Ha();
  }
  function Fa() {
    return [...Ce.querySelectorAll(".bo-col")].flatMap((i) => {
      const f = i.dataset.status;
      if (f === void 0) return [];
      const p = i.getBoundingClientRect();
      return [{ status: f, left: p.left, right: p.right, top: p.top, bottom: p.bottom }];
    });
  }
  function ni(i, f) {
    const p = Ur(Fa(), i, f);
    for (const h of Ce.querySelectorAll(".bo-col")) h.classList.toggle("bo-over", h.dataset.status === p);
  }
  function Oa(i, f) {
    const p = ve;
    if (ve = null, p === null || (p.ghost?.remove(), !p.dragging)) return;
    Ye = !0, setTimeout(() => {
      Ye = !1;
    }, 0);
    const h = i === null || f === null ? null : Ur(Fa(), i, f), g = (Tt ?? []).find((m) => m.id === p.id);
    if (g === void 0 || h === null || Md(g, h) === "none") {
      xt();
      return;
    }
    de(() => qn(s, g.id, h), `已移到「${Gn(h)}」`);
  }
  function oi(i) {
    if (i.cardId === null) return d("span", "bo-avatar bo-avatar-none", "待");
    const f = Bt.get(i.cardId)?.isLead === !0, p = d("span", "bo-avatar");
    return p.append(pd(i.cardId, i.teamId, f)), p;
  }
  function xn(i) {
    return Yt.get(i)?.name ?? i;
  }
  function za() {
    const i = Tt ?? [];
    return [.../* @__PURE__ */ new Set([...Yt.keys(), ...kd(i), ...i.flatMap((p) => p.teams), ...dt.flatMap((p) => p.teams)])].sort((p, h) => xn(p).localeCompare(xn(h)));
  }
  function to() {
    return se ? Xe ?? "all" : "all";
  }
  function eo() {
    const i = to();
    return i === "all" || i === "none" ? null : i;
  }
  function No(i) {
    return i === null ? "未归项目" : dt.find((f) => f.id === i)?.name ?? i;
  }
  function ai() {
    return [...Bt.values()].map((i) => ({ cardId: i.cardId, name: i.name, teamId: i.teamId }));
  }
  function Bo() {
    return JSON.stringify([
      Tt,
      se,
      dt,
      Xe,
      Ve,
      [...Bt.values()].map((i) => [i.cardId, i.name]),
      [...Yt.values()].map((i) => [i.teamId, i.name])
    ]);
  }
  async function ri(i) {
    let f;
    try {
      f = Ad(await t(Lo, { signal: i }));
    } catch (p) {
      if (Bu(p) !== 404) return;
      f = null;
    }
    Z || (se = f !== null, dt = f ?? [], se && (Xe = Ld(Xe, pn, dt)));
  }
  function si(i) {
    Xe = i, pn = i, ns(i), Le = null, me = null, It = null, xt();
  }
  function ja(i, f, p) {
    const h = d("div", "bo-checks");
    i.length === 0 && h.append(d("p", "bo-note", "还没有团队。"));
    for (const g of i) {
      const m = d("label", "bo-check"), v = d("input");
      v.setAttribute("type", "checkbox"), v.checked = f().includes(g), v.addEventListener("change", () => {
        const k = f().filter(($) => $ !== g);
        p(v.checked ? [...k, g] : k);
      }), m.append(v, d("span", void 0, xn(g))), h.append(m);
    }
    return h;
  }
  function Ua() {
    Z || tt !== "board" || ve !== null || Dt || wn(new AbortController().signal);
  }
  async function ii() {
    const i = Kt;
    if (Z || tt !== "board" || i === null || Dt || ve !== null) return;
    let f;
    try {
      f = await t(`${Ie}/${encodeURIComponent(i)}`, { signal: new AbortController().signal });
    } catch {
      return;
    }
    const p = Td(f);
    p === null || Z || Kt !== i || Tt === null || (Tt = Tt.map((h) => h.id === i ? p : h), tt === "board" && Bo() !== He && xt());
  }
  function Ha() {
    if (Z) return;
    const i = tt === "board";
    i && ye === null && (ye = setInterval(Ua, Du)), !i && ye !== null && (clearInterval(ye), ye = null);
    const f = i && Kt !== null;
    f && $e === null && ($e = setInterval(() => {
      ii();
    }, Fu)), !f && $e !== null && (clearInterval($e), $e = null);
  }
  function li() {
    if (zt = !0, nn.teams.length === 0) {
      const i = eo(), f = i === null ? [] : dt.find((p) => p.id === i)?.teams ?? [];
      nn.teams = Vt !== null ? [Vt] : [...f];
    }
    xt();
  }
  function ci(i, f) {
    const p = d("div", "bo-pbar"), h = to(), g = (k) => !k.cancelled && k.status !== "done", m = d("div", "bo-ptabs"), v = (k, $, F) => {
      const H = d("button", "bo-ptab");
      return H.setAttribute("type", "button"), H.setAttribute("aria-pressed", String(h === k)), H.append(d("span", void 0, $), d("b", void 0, String(F))), H.addEventListener("click", () => si(k)), H;
    };
    if (m.append(v("all", "全部", i.filter(g).length)), se) {
      m.append(v("none", "未归项目", i.filter(($) => $.projectId === null && g($)).length));
      for (const $ of dt) {
        if ($.archived) continue;
        m.append(v($.id, $.name, i.filter((H) => H.projectId === $.id && g(H)).length));
        const F = d("button", "bo-ptab bo-ptab-more", "⋯");
        F.setAttribute("type", "button"), F.setAttribute("aria-label", `${$.name} 的菜单`), F.addEventListener("click", () => {
          Le = Le === $.id ? null : $.id, me = null, It = null, xt();
        }), m.append(F);
      }
      const k = d("button", "bo-ptab", Ue === null ? "＋ 新建项目" : "收起");
      k.setAttribute("type", "button"), k.disabled = f || Dt, k.addEventListener("click", () => {
        Ue = Ue === null ? { name: "", teams: [] } : null, xt();
      }), m.append(k);
    }
    return p.append(m), se && Le !== null && p.append(di(Le, f)), se && Ue !== null && p.append(ui(Ue, f)), p;
  }
  function di(i, f) {
    const p = d("div", "bo-pmenu"), h = dt.find((v) => v.id === i);
    if (h === void 0) return p;
    if (It !== null && It.id === i) {
      const v = d("input", "bo-inp");
      v.maxLength = xo, v.value = It.name, v.addEventListener("input", () => {
        It !== null && (It.name = v.value);
      });
      const k = vt("保存改名", () => {
        const F = It?.name ?? "";
        de(() => Ud(s, i, F), "已改名").then((H) => {
          H && (It = null, Le = null, xt());
        });
      }, f), $ = vt("取消", () => {
        It = null, xt();
      });
      return p.append(d("span", "bo-lbl", "改名"), v, k, $), p;
    }
    const g = vt("改名", () => {
      It = { id: i, name: h.name }, xt();
    }, f), m = vt(me === i ? "再点一次确认归档" : "归档", () => {
      if (me !== i) {
        me = i, xt();
        return;
      }
      de(() => Hd(s, i), "已归档").then((v) => {
        v && (me = null, Le = null, xt());
      });
    }, f);
    return p.append(d("span", "bo-lbl", h.name), g, m), p;
  }
  function ui(i, f) {
    const p = d("div", "bo-pform"), h = d("input", "bo-inp");
    h.maxLength = xo, h.placeholder = "项目名字（必填，40 字内）", h.value = i.name, h.addEventListener("input", () => {
      i.name = h.value;
    });
    const g = vt("创建项目", () => {
      const k = i.name, $ = [...i.teams];
      de(async () => {
        const F = await jd(s, k, $);
        F !== null && (Xe = F.id, pn = F.id, ns(F.id)), Ue = null;
      }, "已创建项目");
    }, f);
    g.classList.add("bo-primary");
    const m = vt("取消", () => {
      Ue = null, xt();
    }), v = d("div", "bo-acts");
    return v.append(g, m), p.append(
      Zt("名字", h),
      d("span", "bo-lbl", "参与团队（可多选）"),
      ja(za(), () => i.teams, (k) => {
        i.teams = k;
      }),
      v
    ), p;
  }
  function fi(i) {
    const { tone: f, label: p } = Id(i), h = d("div", `bo-msg bo-tone-${f}`), g = d("div", "bo-msg-h");
    return g.append(d("span", `bo-tag bo-tag-${f}`, p), d("b", void 0, hi(i.by)), d("small", void 0, _n(i.at))), h.append(g, ...Qr(i.text, "bo-msg-t")), i.mentions.length > 0 && h.append(d("small", "bo-msg-at", i.mentions.map((m) => `@${zn(m)}`).join(" "))), h;
  }
  function hi(i) {
    return i === "user" ? "管理员" : i === "system" ? "系统" : zn(i);
  }
  function pi(i) {
    if (i === null || i.round === 0 && i.verdict === null) return "尚未审核";
    const f = i.verdict === "approve" ? "通过" : i.verdict === "rework" ? "退回返工" : "审核中";
    return `第 ${i.round} 轮 · ${f}`;
  }
  function jn(i, f, p) {
    const h = yt === null ? [] : Hr(p, yt.query);
    Xt = Math.min(Xt, Math.max(0, h.length - 1)), f.replaceChildren(
      ...h.map((g, m) => {
        const v = d("button", m === Xt ? "bo-mention-item bo-on" : "bo-mention-item", `@${g.name}`);
        return v.setAttribute("type", "button"), v.addEventListener("click", () => qa(i, f, p, g)), v;
      })
    ), f.classList.toggle("bo-on", h.length > 0);
  }
  function qa(i, f, p, h) {
    const g = yt;
    if (g === null) return;
    const m = i.selectionStart ?? i.value.length, v = Pd(i.value, m, g, h.name);
    i.value = v.text, Ct.text = v.text, Ct.caret = v.caret, yt = null, Xt = 0, i.setSelectionRange?.(v.caret, v.caret), jn(i, f, p), i.focus();
  }
  function Wa(i, f, p) {
    if (Dt) return;
    if (l.uploading) {
      l.flash("附件上传中，完成后再发送。");
      return;
    }
    const h = l.compose(i.value), g = h.text, m = Nd(g, p);
    de(async () => {
      await Od(s, f, g, m), l.drop(h.items), Ct.text = "", Ct.caret = 0, Rn = !0;
    }, "已发送");
  }
  function xt() {
    if (Ce.classList.toggle("bo-on", tt === "board"), pe.classList.toggle("bo-on", tt === "board" && Kt !== null), un.classList.toggle("bo-on", tt === "board" && zt), tt !== "board" || ve !== null) return;
    He = Bo();
    const i = Tt ?? [], f = Tt === null || Ve, p = za(), h = [...Bt.values()].sort((U, G) => U.name.localeCompare(G.name)), g = i.filter((U) => Ed(U, to())), m = g.filter((U) => !U.cancelled && U.status !== "done").length, v = d("div", "bo-bhead"), k = d("select", "bo-inp"), $ = d("option", void 0, "全部团队");
    $.value = "", k.append($, ...p.map((U) => {
      const G = d("option", void 0, xn(U));
      return G.value = U, G;
    })), k.value = Vt ?? "", k.addEventListener("change", () => {
      Vt = k.value === "" ? null : k.value, xt();
    }), v.append(d("b", "bo-btitle", "任务看板"), d("span", "bo-note", `${m} 个未结束`), k), v.append(vt("刷新", () => {
      wn(new AbortController().signal);
    })), f && v.append(d("span", "bo-note bo-warn", Tt === null ? "任务列表未取得，只读。" : "列表刷新失败，显示上次结果，只读。")), re !== null && v.append(d("span", "bo-note", re));
    const F = vt("+ 新建任务", () => li(), f);
    F.classList.add("bo-primary"), v.append(F);
    const H = d("div", "bo-cols");
    for (const U of xd(g, { teamId: Vt })) {
      const G = d("div", "bo-col");
      G.dataset.status = U.status;
      const E = d("div", "bo-colh");
      E.append(d("b", void 0, U.label), d("span", "bo-badge", String(U.tasks.length))), G.append(E);
      for (const R of U.tasks) {
        const N = d("div", R.id === Kt ? "bo-kcard bo-sel" : "bo-kcard");
        N.dataset.id = R.id, N.append(d("span", `bo-strip bo-p-${R.priority}`));
        const O = d("div", "bo-kbody"), et = d("div", "bo-krow");
        to() === "all" && R.projectId !== null && et.append(d("span", "bo-chip", No(R.projectId))), R.teamId && et.append(d("span", "bo-chip", xn(R.teamId))), R.cardId === null && et.append(d("span", "bo-chip bo-unclaimed", "待领取")), R.due && et.append(d("span", "bo-chip bo-due", R.due.slice(0, 10))), R.review !== null && R.review.round > 0 && et.append(d("span", "bo-chip", `审核 第${R.review.round}轮`));
        const ht = d("div", "bo-krow");
        ht.append(oi(R), d("small", void 0, R.cardId === null ? "待领取" : zn(R.cardId))), O.append(et, d("b", void 0, R.title), ht), N.append(O), f || (N.addEventListener("pointerdown", (J) => {
          J.button !== 0 || Dt || (Ye = !1, ve = { id: R.id, pid: J.pointerId, x0: J.clientX, y0: J.clientY, dragging: !1, ghost: null }, N.setPointerCapture(J.pointerId));
        }), N.addEventListener("pointermove", (J) => {
          const lt = ve;
          if (!(lt === null || lt.id !== R.id || J.pointerId !== lt.pid)) {
            if (!lt.dragging && Sd({ x0: lt.x0, y0: lt.y0 }, J.clientX, J.clientY).dragging) {
              lt.dragging = !0;
              const Ht = N.cloneNode(!0);
              Ht.classList.add("bo-ghost"), Ht.style.width = `${N.offsetWidth}px`, document.body.append(Ht), lt.ghost = Ht;
            }
            lt.dragging && lt.ghost !== null && (lt.ghost.style.left = `${J.clientX + 10}px`, lt.ghost.style.top = `${J.clientY + 10}px`, ni(J.clientX, J.clientY));
          }
        }), N.addEventListener("pointerup", (J) => {
          ve?.id === R.id && Oa(J.clientX, J.clientY);
        }), N.addEventListener("pointercancel", () => {
          ve?.id === R.id && Oa(null, null);
        })), N.addEventListener("click", () => {
          if (Ye) {
            Ye = !1;
            return;
          }
          Po(R.id);
        }), G.append(N);
      }
      H.append(G);
    }
    Ce.replaceChildren(v, ci(i, f), H), bi(i, h, f), mi(p, h, f);
  }
  function bi(i, f, p) {
    const h = i.find((rt) => rt.id === Kt) ?? null;
    if (h === null) {
      ge = null, $n = null, pe.replaceChildren();
      return;
    }
    const g = $n === h.id ? ge : null, m = Rn || g === null || g.scrollHeight - g.scrollTop - g.clientHeight < 24, v = g === null ? 0 : g.scrollTop, k = on;
    Rn = !1;
    const $ = d("button", "bo-btn bo-close", "×");
    $.setAttribute("type", "button"), $.addEventListener("click", () => Po(null));
    const F = d("div", "bo-shead");
    F.append(d("b", void 0, h.title), $);
    const H = d("div", "bo-smeta");
    H.append(
      d("small", void 0, `优先级 ${Zo(h.priority)} · 项目 ${No(h.projectId)}`),
      d("small", void 0, `协作团队 ${h.teams.length === 0 ? "无" : h.teams.map((rt) => xn(rt)).join("、")}`),
      d("small", void 0, `负责人 ${h.cardId === null ? "待领取" : zn(h.cardId)} · 截止 ${h.due ?? "无"}`),
      d("small", void 0, `实际审核人 ${h.reviewer === null ? "由用户审核" : zn(h.reviewer)} · ${pi(h.review)}`)
    );
    const U = d("select", "bo-inp");
    for (const rt of Ao) {
      const Me = d("option", void 0, Gn(rt));
      Me.value = rt, U.append(Me);
    }
    U.value = h.status, U.disabled = p || Dt, U.addEventListener("change", () => {
      U.value !== h.status && de(() => qn(s, h.id, U.value), `已改为「${Gn(U.value)}」`);
    }), H.append(d("label", "bo-lbl", "状态"), U);
    const G = d("div", "bo-chat");
    h.comments.length === 0 && G.append(d("p", "bo-note", "还没有消息。在下面写第一条回复，或输入 @ 叫一位成员。"));
    for (const rt of h.comments.slice(-60)) G.append(fi(rt));
    const E = $d(ai(), h.teams, [h.cardId, h.reviewer, h.reviewerCard]), R = d("div", "bo-composer"), N = d("div", "bo-mention"), O = d("textarea", "bo-inp bo-compose-in");
    O.rows = 2, O.maxLength = 2e3, O.placeholder = "写回复（回车发送，Shift+回车换行，输入 @ 选人）", O.value = Ct.text, O.disabled = p, O.addEventListener("focus", () => {
      on = !0;
    }), O.addEventListener("blur", () => {
      on = !1;
    }), O.addEventListener("input", () => {
      Ct.text = O.value, Ct.caret = O.selectionStart ?? O.value.length, yt = Rd(O.value, Ct.caret), Xt = 0, jn(O, N, E);
    }), O.addEventListener("keydown", (rt) => {
      const Me = yt === null ? [] : Hr(E, yt.query), jo = Me.length > 0;
      if (Xt = Math.min(Xt, Math.max(0, Me.length - 1)), jo && (rt.key === "ArrowDown" || rt.key === "ArrowUp")) {
        rt.preventDefault(), Xt = (Xt + (rt.key === "ArrowDown" ? 1 : Me.length - 1)) % Me.length, jn(O, N, E);
        return;
      }
      if (jo && rt.key === "Escape") {
        rt.preventDefault(), rt.stopPropagation?.(), yt = null, jn(O, N, E);
        return;
      }
      if (rt.key === "Enter" && !rt.shiftKey && !rt.isComposing)
        if (rt.preventDefault(), jo) {
          const lr = Me[Xt];
          lr !== void 0 && qa(O, N, E, lr);
        } else
          Wa(O, h.id, E);
    });
    const et = vt("发送", () => Wa(O, h.id, E), p || Dt);
    et.classList.add("bo-primary");
    const ht = sa(), J = d("div", "bo-compose-acts");
    J.append(ra(l), et), ia(O, l), la(R, l), l.mount(ht, () => {
      et.disabled = p || Dt || ce || l.uploading;
    }), R.append(N, ht, O, J), jn(O, N, E);
    const lt = d("div", "bo-acts"), Ht = d("select", "bo-inp");
    Ht.append(...f.map((rt) => {
      const Me = d("option", void 0, rt.name);
      return Me.value = rt.cardId, Me;
    })), lt.append(Ht, vt("分配", () => {
      de(() => Fd(s, h.id, Ht.value), "已分配，自动开工");
    }, p)), lt.append(vt("认领", () => {
      de(() => qd(s, h.id), "已认领");
    }, p || h.cardId !== null));
    const Un = d("input", "bo-inp");
    Un.placeholder = "阻塞原因（必填）";
    const oo = d("div", "bo-acts");
    oo.append(Un, vt("标为阻塞", () => {
      de(() => Wr(s, h.id, Un.value), "已阻塞");
    }, p));
    const Fo = d("div", "bo-acts");
    h.status !== "done" && Fo.append(vt("完成", () => {
      de(() => qn(s, h.id, "done"), "已完成");
    }, p)), Fo.append(vt("取消任务", () => {
      de(() => qr(s, h.id), "已取消");
    }, p));
    const Oo = d("details", "bo-hist");
    Oo.append(d("summary", void 0, "历史"));
    for (const rt of h.history.slice(-30)) Oo.append(d("small", void 0, `${rt.at ?? ""} ${rt.by}：${rt.action}`));
    const Si = h.body ? Qr(h.body, "bo-note", 600) : [d("p", "bo-note", "（无说明）")], zo = [F];
    re !== null && zo.push(d("p", "bo-note", re)), zo.push(H, ...Si, G, R, lt, oo, Fo, Oo), pe.replaceChildren(...zo), $n = h.id, ge = G, G.scrollTop = m ? G.scrollHeight : v, k && !p && (O.focus(), O.setSelectionRange?.(Ct.caret, Ct.caret));
  }
  function mi(i, f, p) {
    if (!zt) {
      un.replaceChildren();
      return;
    }
    const h = nn, g = d("input", "bo-inp");
    g.maxLength = 80, g.placeholder = "任务标题（必填，80 字内）", g.value = h.title, g.addEventListener("input", () => {
      h.title = g.value;
    });
    const m = d("textarea", "bo-inp");
    m.placeholder = "说明（可选）", m.value = h.body, m.addEventListener("input", () => {
      h.body = m.value;
    });
    const v = d("select", "bo-inp");
    for (const [J, lt] of [["normal", "普通"], ["low", "低"], ["high", "高"]]) {
      const Ht = d("option", void 0, lt);
      Ht.value = J, Ht.selected = h.priority === J, v.append(Ht);
    }
    v.addEventListener("change", () => {
      h.priority = v.value;
    });
    const k = d("input", "bo-inp");
    k.placeholder = "截止（可选）2026-11-20", k.value = h.due, k.addEventListener("input", () => {
      h.due = k.value;
    });
    const $ = d("select", "bo-inp"), F = d("option", void 0, "（空，待领取）");
    F.value = "", $.append(F, ...f.map((J) => {
      const lt = d("option", void 0, J.name);
      return lt.value = J.cardId, lt;
    })), $.value = h.card, $.addEventListener("change", () => {
      h.card = $.value;
    });
    const H = d("select", "bo-inp"), U = d("option", void 0, "默认：主团队队长");
    U.value = "", H.append(U, ...f.map((J) => {
      const lt = d("option", void 0, J.name);
      return lt.value = J.cardId, lt;
    })), H.value = h.reviewer, H.addEventListener("change", () => {
      h.reviewer = H.value;
    });
    const G = d("button", "bo-btn bo-close", "×");
    G.setAttribute("type", "button"), G.addEventListener("click", () => {
      zt = !1, xt();
    });
    const E = sa(), R = vt("创建任务", () => {
      if (u.uploading) {
        u.flash("附件上传中，完成后再创建。");
        return;
      }
      const J = u.compose(h.body), lt = { title: h.title, body: J.text, priority: h.priority, due: h.due }, Ht = h.card === "" ? null : h.card, Un = { teams: [...h.teams], cardId: Ht, reviewerCard: h.reviewer === "" ? null : h.reviewer, projectId: eo() };
      de(async () => {
        await zd(s, lt, Un), u.drop(J.items), h.title = "", h.body = "", h.due = "", h.card = "", h.reviewer = "";
      }, Ht === null ? "已创建" : "已创建，已分配，自动开工").then((oo) => {
        oo && (zt = !1, xt());
      });
    }, p);
    R.classList.add("bo-primary"), u.mount(E, () => {
      R.disabled = p || ce || u.uploading;
    });
    const N = d("div", "bo-shead");
    N.append(d("b", void 0, "新建任务"), G);
    const O = d("div", "bo-field");
    O.append(
      d("span", void 0, "协作团队（可多选，第一个为主团队）"),
      ja(i, () => h.teams, (J) => {
        h.teams = J;
      })
    );
    const et = d("div", "bo-att-field");
    et.append(Zt("说明", m), E, ra(u)), ia(m, u), la(et, u);
    const ht = d("div", "bo-dialog");
    ht.append(N, d("p", "bo-note", `归属：${No(eo())}（在上方页签切换）`)), re !== null && ht.append(d("p", "bo-note", re)), ht.append(
      Zt("标题", g),
      et,
      Zt("优先级", v),
      Zt("截止", k),
      O,
      Zt("负责人（空 = 待领取）", $),
      Zt("审核人（空 = 默认队长）", H),
      R
    ), un.replaceChildren(ht);
  }
  function gi(i, f) {
    jt = i, Jt = null, it.to = f, ue(), Qt(), ze.querySelector('input[placeholder^="一句留言"]')?.focus();
  }
  function yi(i) {
    const f = [d("div", "bo-lbl", "任务与留言")];
    Jt !== null && f.push(d("p", "bo-note", Jt));
    for (const R of Ke) {
      if (R.to !== i.cardId) continue;
      const N = d("div", "bo-task");
      N.append(d("b", void 0, `${R.kind === "task" ? "任务" : "留言"} · 提交中`), d("span", void 0, R.title)), f.push(N);
    }
    if (Tt === null)
      f.push(d("p", "bo-note bo-warn", Ve ? "任务列表未取得，暂时看不到它的任务。" : "正在读取任务…"));
    else {
      const R = Tt.filter((N) => N.cardId === i.cardId && !N.cancelled).slice(0, 8);
      R.length === 0 && Ke.length === 0 && f.push(d("p", "bo-note", "它现在没有任务或留言。"));
      for (const N of R) {
        const O = d("div", "bo-task");
        O.append(d("b", void 0, `${N.kind === "task" ? "任务" : "留言"} · ${Zo(N.priority)} · ${Gn(N.status)}`)), O.append(d("span", void 0, N.title)), N.body && O.append(d("small", void 0, ka(N.body).text.slice(0, 120)));
        const et = N.comments.length > 0 ? N.comments[N.comments.length - 1] : void 0;
        if (et !== void 0 && O.append(d("small", void 0, "回复：" + (ka(et.text).text || "（附件）"))), N.status === "todo" || N.status === "in_progress" || N.status === "in_review") {
          const ht = d("div", "bo-acts");
          N.status === "todo" && ht.append(vt("开始", () => {
            Zn(() => qn(s, N.id, "in_progress"), "已标为进行中");
          })), ht.append(vt("完成", () => {
            Zn(() => qn(s, N.id, "done"), "已标为完成");
          })), ht.append(vt("阻塞", () => {
            Zn(() => Wr(s, N.id, "在办公室标为阻塞"), "已标为阻塞");
          })), ht.append(vt("取消", () => {
            Zn(() => qr(s, N.id), "已取消");
          })), O.append(ht);
        }
        f.push(O);
      }
    }
    const p = d("div", "bo-form"), h = d("input", "bo-inp");
    h.maxLength = 80, h.placeholder = "任务标题（必填，80 字内）", h.value = it.title, h.addEventListener("input", () => {
      it.title = h.value;
    });
    const g = d("textarea", "bo-inp");
    g.maxLength = 2e3, g.placeholder = "说明（可空）", g.value = it.body, g.addEventListener("input", () => {
      it.body = g.value;
    });
    const m = d("select", "bo-inp");
    for (const R of ["low", "normal", "high"]) {
      const N = d("option", void 0, Zo(R));
      N.value = R, N.selected = it.priority === R, m.append(N);
    }
    m.addEventListener("change", () => {
      it.priority = m.value;
    });
    const v = d("input", "bo-inp");
    v.placeholder = "截止 2026-11-20 或 2026-11-20T18:00（可空）", v.value = it.due, v.addEventListener("input", () => {
      it.due = v.value;
    });
    const k = () => {
      it.title = "", it.body = "", it.due = "";
    }, $ = () => {
      if (c.uploading) {
        c.flash("附件上传中，完成后再分配。");
        return;
      }
      const R = c.compose(it.body), N = { title: it.title, body: R.text, priority: it.priority, due: it.due }, O = Eo(N);
      if (O.length > 0) {
        Jt = O.join("；"), ue();
        return;
      }
      Ba("task", null, i.cardId, it.title.trim(), R.text.trim(), () => Bd(s, i.cardId, N, eo()), "已分配，自动开工", () => {
        k(), c.drop(R.items);
      });
    }, F = sa(), H = d("div", "bo-att-field");
    H.append(Zt("说明", g), F, ra(c)), ia(g, c), la(H, c);
    const U = vt("分配任务", $, ce);
    c.mount(F, () => {
      U.disabled = ce || c.uploading;
    }), p.append(
      d("div", "bo-lbl", "分配任务"),
      Zt("标题", h),
      H,
      Zt("优先级", m),
      Zt("截止", v),
      U
    ), f.push(p);
    const G = (q?.seats ?? []).filter((R) => R.cardId !== i.cardId), E = d("div", "bo-form");
    if (E.append(d("div", "bo-lbl", "交流（让它走去找另一个 Bot 说一句；也可以把它拖到另一个 Bot 上）")), G.length === 0)
      E.append(d("p", "bo-note", "没有其他身份卡可以交流。"));
    else {
      G.some((et) => et.cardId === it.to) || (it.to = G[0]?.cardId ?? "");
      const R = d("select", "bo-inp");
      for (const et of G) {
        const ht = d("option", void 0, `${et.name}${et.teamName ? "（" + et.teamName + "）" : ""}`);
        ht.value = et.cardId, ht.selected = it.to === et.cardId, R.append(ht);
      }
      R.addEventListener("change", () => {
        it.to = R.value;
      });
      const N = d("input", "bo-inp");
      N.maxLength = 2e3, N.placeholder = "一句留言（会显示在它头顶）", N.value = it.text, N.addEventListener("input", () => {
        it.text = N.value;
      });
      const O = () => {
        const et = it.text.trim();
        if (!et) {
          Jt = "留言不能为空", ue();
          return;
        }
        const ht = it.to;
        Ba("chat", i.cardId, ht, et.slice(0, 80), et.length > 80 ? et : "", () => Dd(s, i.cardId, ht, et), "已发出，它会走过去", () => {
          it.text = "";
        });
      };
      E.append(Zt("对方", R), Zt("留言", N), vt("发送交流", O, ce));
    }
    return f.push(E), f;
  }
  function ue() {
    const i = jt === null ? void 0 : Bt.get(jt);
    if (jt !== null && i === void 0 && (jt = null), i === void 0) {
      ze.classList.remove("bo-on"), ze.replaceChildren();
      return;
    }
    const f = d("button", "bo-btn", "关闭 (Esc)");
    f.setAttribute("type", "button"), f.addEventListener("click", () => Va());
    const p = d("dl", "bo-kv"), h = [
      ["团队", i.teamName ?? "—"],
      ["正在", at.has(i.cardId) ? ks(at.get(i.cardId)) + (at.get(i.cardId)?.asker ? `（${at.get(i.cardId)?.asker} 在问）` : "") : "空闲"],
      ["角色", i.role ?? "—"],
      ["网关状态", i.rawStatus ?? "—"],
      ["映射状态", es[i.state]],
      ["队长", i.isLead === null ? "—" : i.isLead ? "是" : "否"],
      ["在飞", Mt(i.active)],
      ["最近活动", _n(i.lastActivityAt)],
      ["最近请求", _n(i.lastRequestAt)],
      ["记忆数", Mt(i.memoryCount)],
      ["Key 数", Mt(i.keyCount)],
      ["身份卡", i.cardId]
    ];
    for (const [v, k] of h)
      p.append(d("dt", void 0, v), d("dd", void 0, k));
    const g = d("h3", void 0, i.name), m = [f, g, p];
    if (m.push(d("div", "bo-lbl", "最近工具调用")), !i.recentAvailable)
      m.push(d("p", "bo-note bo-warn", "实时调用源未取得，最近调用未知（不代表没有调用）。"));
    else if (i.recentRuns.length === 0)
      m.push(d("p", "bo-note", "网关窗口内没有该身份卡的调用记录。"));
    else {
      const v = d("ul", "bo-calls");
      v.append(
        ...i.recentRuns.slice(0, 8).map((k) => {
          const $ = d("li");
          return $.append(d("span", void 0, Ma(k.at)), d("span", void 0, `${k.tool ?? "工具调用"} · ${k.state}`)), $;
        })
      ), m.push(v);
    }
    m.push(...yi(i)), m.push(d("p", "bo-readonly", "分配任务、交流与状态修改只在你点击按钮后才发出请求，页面不会自动写入。")), ze.replaceChildren(...m), ze.classList.add("bo-on");
  }
  function Ga() {
    ae === "loading" && q === null ? (be.textContent = "正在读取网关数据…", be.classList.add("bo-on")) : ae === "error" && q === null ? (be.textContent = `无法读取网关数据：${fn ?? "未知错误"}。10 秒后自动重试。`, be.classList.add("bo-on")) : (be.textContent = "", be.classList.remove("bo-on"));
  }
  function Ka() {
    ae === "error" && q !== null ? (Ae.textContent = `数据刷新失败，显示上次数据：${fn ?? ""}`, Ae.classList.add("bo-on")) : (Ae.textContent = "", Ae.classList.remove("bo-on"));
  }
  function vi() {
    St.setAttribute("aria-pressed", String(tt === "overview")), ft.setAttribute("aria-pressed", String(tt === "team")), gt.setAttribute("aria-pressed", String(tt === "people")), oe.setAttribute("aria-pressed", String(tt === "board")), Rt.setAttribute("aria-pressed", "false"), mt.hidden = tt === "overview", Gt.classList.toggle("bo-on", tt === "people"), Ce.classList.toggle("bo-on", tt === "board"), ft.disabled = q === null || q.rooms.length === 0;
  }
  function Do() {
    vi(), Ga(), Ka(), Us(), Hs(), Ws(), Gs(), Pa(), Xs(), xt(), ue(), an = "";
  }
  function kn(i, f) {
    if (i === "team") {
      const p = f ?? qe ?? q?.rooms[0]?.teamId ?? null;
      if (p === null) return;
      qe = p;
    }
    tt = i, We = null, we = 0, xe = 0, Re = null, Do(), Qt(), Ha(), tt === "board" && Ua();
  }
  function Xa(i) {
    kn("team", i);
  }
  function Ya(i) {
    jt = i, Jt = null, ue(), Qt();
  }
  function Va() {
    jt = null, ue();
  }
  function Ja() {
    if (tt === "board" && (zt || Kt !== null)) {
      zt = !1, Po(null);
      return;
    }
    if (ze.classList.contains("bo-on")) {
      Va();
      return;
    }
    tt !== "overview" && kn("overview");
  }
  St.addEventListener("click", () => kn("overview")), ft.addEventListener("click", () => kn("team")), gt.addEventListener("click", () => kn("people")), oe.addEventListener("click", () => kn("board")), Rt.addEventListener("click", () => document.querySelector('.rail-btn[data-view="star"]')?.click()), mt.addEventListener("click", () => Ja());
  const Za = (i) => {
    if (Z) return;
    const f = On(vn(i).x, vn(i).y);
    $t = { x: i.clientX, y: i.clientY, panX: we, panY: xe, moved: 0, from: f !== null && f.kind === "seat" ? f.id : null }, A.setPointerCapture?.(i.pointerId);
  }, Qa = (i) => {
    if (Z) return;
    if ($t !== null) {
      const g = i.clientX - $t.x, m = i.clientY - $t.y;
      $t.moved = Math.max($t.moved, Math.abs(g), Math.abs(m)), $t.moved > ts && $t.from === null && (A.classList.add("bo-drag"), we = $t.panX + Math.round(g * _), xe = $t.panY + Math.round(m * _), Qt());
      return;
    }
    const f = vn(i), p = On(f.x, f.y), h = p?.kind === "seat" ? p.id : null;
    A.classList.toggle("bo-pick", p !== null), h !== Re && (Re = h, Qt());
  };
  function wi(i, f) {
    if (z === null) return null;
    const p = sn(), h = Fn(p), g = (i - h.ox) / p, m = (f - h.oy) / p;
    for (const v of z.rooms) {
      const k = v.rect;
      if (g >= k.x && g < k.x + k.w && m >= k.y && m < k.y + k.h) return v;
    }
    return null;
  }
  let no = null;
  function xi(i) {
    const f = Yt.get(i)?.name ?? null;
    if (f === null || f === "") return;
    const p = Date.now();
    if (no !== null && no.teamId === i && p - no.at < 450) return;
    no = { teamId: i, at: p };
    const h = globalThis.BotWorkbench, g = h?.openRoom;
    if (typeof g != "function") return;
    const m = g.call(h, f);
    m instanceof Promise && m.catch(() => {
    });
  }
  const tr = (i) => {
    if (Z) return;
    const f = $t;
    if ($t = null, A.classList.remove("bo-drag"), f === null) return;
    const p = vn(i);
    if (f.moved > ts) {
      if (f.from !== null) {
        const m = On(p.x, p.y);
        m !== null && m.kind === "seat" && m.id !== f.from && gi(f.from, m.id);
      }
      return;
    }
    const h = On(p.x, p.y);
    if (h !== null && h.kind === "seat") {
      Ya(h.id);
      return;
    }
    if (Qn()) return;
    const g = wi(p.x, p.y);
    g !== null && xi(g.teamId);
  }, er = (i) => {
    if (Z || z === null || Qn()) return;
    i.preventDefault();
    const f = sn(), p = Math.min(Wn, Math.max(po, f + (i.deltaY < 0 ? 0.5 : -0.5)));
    if (p === f) return;
    const h = vn(i), g = Fn(f), m = (h.x - g.ox) / f, v = (h.y - g.oy) / f;
    We = p;
    const k = La(p);
    we = Math.round(h.x - m * p - k.ox), xe = Math.round(h.y - v * p - k.oy), Qt();
  }, ki = {
    w: [0, 1],
    arrowup: [0, 1],
    s: [0, -1],
    arrowdown: [0, -1],
    a: [1, 0],
    arrowleft: [1, 0],
    d: [-1, 0],
    arrowright: [-1, 0]
  }, nr = (i) => {
    if (Z) return;
    if (i.key === "Escape") {
      Ja();
      return;
    }
    const f = i.target?.tagName ?? "";
    if (f === "INPUT" || f === "TEXTAREA" || f === "SELECT" || z === null || Qn()) return;
    const p = i.key.toLowerCase(), h = ki[p];
    if (h !== void 0) {
      i.preventDefault();
      const g = Math.round(48 * _);
      we += h[0] * g, xe += h[1] * g, Qt();
      return;
    }
    if (p === "+" || p === "=" || p === "-" || p === "_") {
      i.preventDefault();
      const g = sn();
      We = Math.min(Wn, Math.max(po, g + (p === "+" || p === "=" ? 0.5 : -0.5))), Qt();
    }
  }, or = (i) => {
    if (Z || z === null) return;
    const f = vn(i), p = On(f.x, f.y);
    p !== null && p.kind === "room" && Xa(p.id);
  };
  A.addEventListener("pointerdown", Za), A.addEventListener("pointermove", Qa), A.addEventListener("pointerup", tr), A.addEventListener("pointercancel", () => {
    $t = null, A.classList.remove("bo-drag");
  }), A.addEventListener("wheel", er, { passive: !1 }), o.addEventListener("keydown", nr), A.addEventListener("dblclick", or);
  function Mi(i) {
    const f = A.getContext("2d");
    if (f === null) return;
    f.fillStyle = Lu, f.fillRect(0, 0, gn(), yn());
    const p = typeof P.getContext == "function" ? P.getContext("2d") : null;
    if (p !== null && p.clearRect(0, 0, gn(), yn()), z === null || hn === null || Qn()) return;
    const h = sn(), g = Fn(h);
    js(h, g), ti(i), ot = ot.map((E) => Number.isNaN(E.start) ? { ...E, start: i } : E), ot = ot.map((E) => E.kind === "wander" && !Da(E.walkerCard) ? du(E, i) : E), ei(i);
    const m = Vr(ot, i);
    ot = m.live;
    const v = new Set(m.poses.map((E) => E.walkerCard)), k = [];
    for (const E of z.rooms)
      E.seats.forEach((R, N) => {
        const O = Bt.get(R.cardId);
        O !== void 0 && k.push({
          cardId: O.cardId,
          state: O.state,
          active: O.active,
          isLead: O.isLead === !0,
          tool: O.recentTool,
          index: N,
          roomIndex: E.index,
          hue: ya(E.teamId),
          hovered: Re === O.cardId,
          selected: jt === O.cardId,
          open: Bn.get(O.cardId) ?? 0,
          away: v.has(O.cardId),
          act: at.get(O.cardId) ?? null
        });
      });
    const $ = new Map(k.map((E) => [E.cardId, { hue: E.hue, isLead: E.isLead }])), F = new Set(Ot?.active ?? []), H = [];
    for (const E of m.poses) {
      const R = $.get(E.walkerCard);
      if (R === void 0) continue;
      const N = E.kind === "assembly" && E.phase === "talk";
      H.push({
        cardId: E.walkerCard,
        x: E.cell.x * xa,
        y: E.cell.y * xa,
        hue: R.hue,
        isLead: R.isLead,
        phase: E.phase,
        text: E.phase === "talk" && E.text !== "" ? ru(E.text) : null,
        hold: N,
        act: N && F.has(E.walkerCard) ? at.get(E.walkerCard) ?? null : null
      });
    }
    const U = z.rooms.map((E) => (Yt.get(E.teamId)?.inFlight ?? 0) > 0), G = { world: z, seats: k, walkers: H, meeting: Ot?.title ?? null, roomBusy: U, now: i, ox: g.ox, oy: g.oy, zoom: h, dpr: _, overlay: p };
    ad(f, hn, G);
  }
  function _i(i) {
    if (Ft = null, Z || !w()) return;
    const f = globalThis.performance?.now?.() ?? Date.now();
    Mi(i), Ys((globalThis.performance?.now?.() ?? Date.now()) - f), Qt();
  }
  function Qt() {
    Z || Ft !== null || !w() || (Ft = y(_i));
  }
  const ar = () => {
    Z || (w() ? Qt() : Ft !== null && (b(Ft), Ft = null));
  };
  o.addEventListener("visibilitychange", ar);
  const rr = () => {
    if (Z) return;
    const i = L(), f = (p) => String(p).padStart(2, "0");
    Et.textContent = `${f(i.getHours())}:${f(i.getMinutes())}:${f(i.getSeconds())}`;
  };
  rr(), C = setInterval(rr, 1e3);
  async function sr() {
    if (!(Z || ie || !w())) {
      ie = !0;
      try {
        const i = await r("/api/bot-runtime/activity"), f = i !== null && i.ok === !0 && i.data !== void 0 ? i.data : null, p = /* @__PURE__ */ new Map();
        for (const m of f?.bots ?? [])
          typeof m.card_id == "string" && p.set(m.card_id, xc(m));
        at = p;
        const h = K.update(jc(f?.assemblies));
        Ot = h === null ? null : { roomId: h.roomId, title: Hc(h.name), cards: h.cards, active: h.active };
        const g = f?.chats ?? [];
        if (nt === null)
          nt = new Set(g.map((m) => m.id));
        else if (z !== null && le !== null) {
          const m = [];
          for (const v of g) {
            if (nt.has(v.id) || v.card_id === null) continue;
            nt.add(v.id);
            const k = [...Bt.values()].find(($) => $.cardId !== v.card_id && (v.text.includes("@" + $.name) || v.text.includes("@" + $.cardId)));
            k !== void 0 && m.push({ key: `room-${v.id}`, kind: "chat", fromCard: v.card_id, toCard: k.cardId, text: v.text.replace(/@\S+\s*/g, "").trim() });
          }
          m.length > 0 && (ot = [...ot, ...ea(m, (v) => Ge.get(v) ?? null, le, z, Number.NaN, ot)]);
        }
      } catch {
        at = /* @__PURE__ */ new Map(), Ot = null;
      } finally {
        ie = !1;
      }
      jt !== null && ue(), Qt();
    }
  }
  Y = setInterval(() => {
    sr();
  }, 2e3), sr(), Ea(), Do(), Qt(), Ra(!1);
  const ir = {
    perf: () => Vs(),
    snapshot: () => Js(),
    tick: async () => {
      Z || (Ea(), await Ra(!0));
    },
    destroy: () => {
      Z || (Z = !0, Ft !== null && b(Ft), Ft = null, je !== null && je.abort(), je = null, C !== null && clearInterval(C), Y !== null && clearInterval(Y), Y = null, ye !== null && clearInterval(ye), $e !== null && clearInterval($e), ye = null, $e = null, C = null, o.removeEventListener("visibilitychange", ar), o.removeEventListener("keydown", nr), A.removeEventListener("dblclick", or), A.removeEventListener("pointerdown", Za), A.removeEventListener("pointermove", Qa), A.removeEventListener("pointerup", tr), A.removeEventListener("wheel", er), q = null, z = null, hn = null, Bt = /* @__PURE__ */ new Map(), Yt = /* @__PURE__ */ new Map(), x.clear(), e.replaceChildren());
    }
  };
  return Object.defineProperty(e, "__boOffice", { value: ir, configurable: !0 }), ir;
}
const Ou = 1e4;
function Uu(e, t, n = {}) {
  const o = n.timeouts === void 0 ? new ba(t) : new ba(t, n.timeouts), { timeouts: a, ...r } = n, s = Vl(e, { ...r, baseUrl: ds, client: o, fill: !0 });
  return {
    ...s,
    tick: () => {
      o.markAutoTick();
      try {
        return s.refresh();
      } finally {
        o.clearAutoTick();
      }
    }
  };
}
const zu = {
  setInterval: (e, t) => globalThis.setInterval(e, t),
  clearInterval: (e) => globalThis.clearInterval(e)
};
function Hu(e, t, n = Ou, o = zu) {
  let a = !1;
  const r = o.setInterval(() => {
    a || !t() || e.tick();
  }, n);
  return () => {
    a || (a = !0, o.clearInterval(r));
  };
}
export {
  Ou as REFRESH_INTERVAL_MS,
  Uu as mountGateway,
  ju as mountOffice,
  Hu as startRefresh
};
