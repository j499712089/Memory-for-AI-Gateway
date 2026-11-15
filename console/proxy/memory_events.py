# -*- coding: utf-8 -*-
"""Bounded read-only memory events. No imports of modules with worker side effects.

Wire snapshot(vector=mv, profiles=layers) behind the existing admin gate.
First response is a history baseline; callers deduplicate event_id and animate only
subsequently observed IDs. `after` is an inclusive UTC timestamp overlap filter,
not a durable cursor: this is a bounded snapshot, not a lossless event journal.
Native jobs prove task state, never knowledge-layer updates. No payload/body,
path, title, error text, API key or conversation text is returned.
"""
import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = r"F:\memory_plus\.runtime\memory-gateway.db"
MAX_LIMIT = 200
NATIVE_LABELS = {"L0": "原始对话", "L1": "任务纪要", "L2": "知识经验", "L3": "团队身份", "L4": "长期准则"}
KNOWLEDGE_LABELS = {"L0": "对话原话", "L1": "记忆卡片", "L2": "项目简报", "L3": "岗位说明"}
QUEUES = {"l1_refine": ("classify", "L1"), "l2_promote": ("l2_promote", "L2"),
          "l3_promote": ("l3_promote", "L3"), "l4_promote": ("l4_promote", "L4")}


def _time(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return None
        return dt.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    except ValueError:
        return None


def _id(value):
    # All identifiers are bounded, never copy arbitrary descriptions or payloads.
    return value if isinstance(value, str) and len(value) <= 160 and all(c.isalnum() or c in "_:-." for c in value) else None


def _event(namespace, source, record_id, at, stage, layer, status, team_id=None,
           agent_id=None, actor=None, evidence=None, **refs):
    at = _time(at)
    if not at or not _id(record_id):
        return None
    key = "|".join((namespace, source, record_id, at, stage, status))
    label = (KNOWLEDGE_LABELS if namespace == "knowledge" else NATIVE_LABELS)[layer]
    ev = {"event_id": hashlib.sha256(key.encode()).hexdigest()[:32], "at": at,
          "namespace": namespace, "stage": stage, "layer": layer, "status": status,
          "team_id": _id(team_id), "agent_id": _id(agent_id), "actor": actor,
          "source": source, "label": label,
          "summary": label + ({"success": "已更新", "processing": "处理中", "pending": "等待处理",
                                "completed": "任务已完成（未确认资产更新）", "failed": "处理失败",
                                "retired": "任务已退役"}.get(status, "状态未知")),
          "evidence": dict(evidence or {}, table=source, record_id=record_id)}
    ev.update({k: _id(v) for k, v in refs.items()})
    return ev


def _native(con, cap, team_id, warnings):
    out = []
    params = (team_id, cap) if team_id else (cap,)
    where = " AND e.team_id=?" if team_id else ""
    queries = {
        "turn_events": ("SELECT e.id,e.created_at,e.team_id,e.turn_id,e.conversation_id,e.session_id,e.event_type,e.status,s.agent_id "
                        "FROM turn_events e LEFT JOIN sessions s ON s.id=e.session_id AND s.team_id=e.team_id WHERE e.event_type='inbound_persisted'" + where + " ORDER BY e.created_at DESC,e.id DESC LIMIT ?"),
        "jobs": ("SELECT id,queue,status,team_id,agent_id,asset_id,retry_count,created_at,started_at,finished_at,"
                 "CASE WHEN dead_letter_reason LIKE 'retired:%' THEN 1 ELSE 0 END retired FROM jobs "
                 "WHERE queue IN ('l1_refine','l2_promote','l3_promote','l4_promote')" +
                 (" AND team_id=?" if team_id else "") +
                 " ORDER BY coalesce(finished_at,started_at,created_at) DESC,id DESC LIMIT ?"),
        "assets": ("SELECT id,team_id,identity_card_id,asset_type,status,version,updated_at FROM assets "
                   "WHERE asset_type IN ('l1','l2','l3','l4')" + (" AND team_id=?" if team_id else "") +
                   " ORDER BY updated_at DESC,id DESC LIMIT ?")}
    for table, sql in queries.items():
        try:
            rows = [dict(r) for r in con.execute(sql, params)]
        except sqlite3.Error:
            warnings.append(table + "_unavailable")
            continue
        for r in rows:
            if table == "turn_events":
                status = "success" if r["status"] == "ok" else "unknown"
                # Same fact can support either vocabulary, always tagged explicitly.
                for ns in ("knowledge", "native"):
                    out.append(_event(ns, table, r["id"], r["created_at"], "l0_persisted", "L0", status,
                                      r["team_id"], agent_id=r.get("agent_id"), evidence={"event_type": "inbound_persisted", "status": "ok" if status == "success" else "unknown"},
                                      turn_id=r["turn_id"], conversation_id=r["conversation_id"], session_id=r["session_id"]))
            elif table == "jobs":
                stage, layer = QUEUES[r["queue"]]
                status = "retired" if r["retired"] else {"pending": "pending", "processing": "processing", "done": "completed", "failed": "failed", "dead_letter": "failed"}.get(r["status"], "unknown")
                at = r["finished_at"] or r["started_at"] or r["created_at"]
                out.append(_event("native", table, r["id"], at, stage, layer, status, r["team_id"], r["agent_id"],
                                  "memory-librarian", {"queue": r["queue"], "state": status, "retry_count": r["retry_count"], "scope": "job_state_only"},
                                  job_id=r["id"], asset_id=r["asset_id"]))
            else:
                layer = r["asset_type"].upper()
                out.append(_event("native", table, r["id"], r["updated_at"], layer.lower() + "_updated", layer,
                                  "success", r["team_id"], actor="memory-librarian",
                                  evidence={"asset_type": r["asset_type"], "version": r["version"], "scope": "asset_metadata_update"},
                                  asset_id=r["id"], card_id=r["identity_card_id"]))
    return out


def _knowledge(vector, profiles, card_teams, warnings):
    out = []
    if vector is not None:
        try:
            # Already loaded module only. Do not call status/_sources/_conversation_threads.
            with vector._lock:
                index = [{k: it.get("data", {}).get(k) for k in ("id", "source_id", "team_id", "card_id")} for it in vector._store["index"]]
                build = {k: vector._build.get(k) for k in ("running", "started_at")}
            state = vector._read_state()
            by_source = {}
            for it in index:
                by_source.setdefault(it["source_id"], []).append(it)
            for sid, rec in state.get("sources", {}).items():
                if not isinstance(rec, dict):
                    continue
                items = [x for x in by_source.get(sid, []) if x["id"] in rec.get("entries", [])]
                if not items or not rec.get("at"):
                    continue
                teams = {x["team_id"] for x in items}
                team = next(iter(teams)) if len(teams) == 1 else None
                cards = {x["card_id"] for x in items}
                card = next(iter(cards)) if len(cards) == 1 else None
                # Hash source IDs; note/file source IDs may contain human titles.
                rid = hashlib.sha256(str(sid).encode()).hexdigest()[:32]
                out.append(_event("knowledge", "librarian.sources", rid, rec["at"], "l1_updated", "L1", "success", team,
                                  actor="memory-librarian", evidence={"scope": "indexed_cards", "entries": len(items)}, card_id=card))
            if build.get("running"):
                out.append(_event("knowledge", "librarian.build", "current", build.get("started_at"), "classify", "L1",
                                  "processing", actor="memory-librarian", evidence={"scope": "global_build_no_team_attribution"}))
        except (AttributeError, KeyError, TypeError, ValueError, OSError):
            warnings.append("knowledge_cards_unavailable")
    if profiles is not None:
        try:
            for scope, rec in profiles._load().items():
                if scope.startswith("team:"):
                    layer, team, card = "L2", scope[5:], None
                elif scope.startswith("card:"):
                    layer, card = "L3", scope[5:]
                    team = card_teams.get(card)
                else:
                    continue
                # User override is the effective profile; an auto refresh under it is not an effective update.
                overridden = bool(rec.get("user"))
                at = rec.get("user_at") if overridden else rec.get("auto_at")
                if not at or not (rec.get("user") if overridden else rec.get("auto")):
                    continue
                out.append(_event("knowledge", "profiles", scope, at, layer.lower() + "_updated", layer, "success", team,
                                  actor="user" if overridden else "memory-librarian",
                                  evidence={"scope": "effective_profile_metadata", "method": "user" if overridden else "auto",
                                            "inputs": rec.get("inputs") if isinstance(rec.get("inputs"), int) else None}, card_id=card))
        except (AttributeError, TypeError, ValueError, OSError):
            warnings.append("knowledge_profiles_unavailable")
    return out


def activity_snapshot(window_s=60, *, db_path=DEFAULT_DB, now=None, stale_after_s=120,
                      include_event_rate=True):
    """Return aggregate request activity only; never select or return turn content.

    ``requests`` counts ledger rows created in the rolling window. Inbound and
    finished RPM are normalized to one minute. Concurrency uses the gateway's
    authoritative open + incomplete predicate; stale is a separate subset.
    Optional turn_events rate is metadata-event volume, not request volume.
    """
    window_s = max(1, min(3600, int(window_s)))
    stale_after_s = max(5, min(86400, int(stale_after_s)))
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    now = now.astimezone(timezone.utc)
    cutoff = now.timestamp() - window_s
    stale_cutoff = now.timestamp() - stale_after_s
    since = datetime.fromtimestamp(cutoff, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    stale_since = datetime.fromtimestamp(stale_cutoff, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    until = now.isoformat(timespec="microseconds").replace("+00:00", "Z")
    result = {"window_s": window_s, "requests": 0, "inbound_rpm": 0.0,
              "finished": 0, "finish_rpm": 0.0, "concurrency": 0,
              "stale": 0, "event_rpm": None, "warnings": []}
    try:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            con.execute("PRAGMA query_only=ON")
            row = con.execute(
                "SELECT "
                "SUM(CASE WHEN created_at>=? AND created_at<=? THEN 1 ELSE 0 END), "
                "SUM(CASE WHEN completed_at>=? AND completed_at<=? THEN 1 ELSE 0 END), "
                "SUM(CASE WHEN recording_state='open' AND completed_at IS NULL THEN 1 ELSE 0 END), "
                "SUM(CASE WHEN recording_state='open' AND completed_at IS NULL AND created_at<? THEN 1 ELSE 0 END) "
                "FROM turn_ledger",
                (since, until, since, until, stale_since)).fetchone()
            requests, finished, concurrency, stale = (int(x or 0) for x in row)
            result.update(requests=requests, inbound_rpm=round(requests * 60.0 / window_s, 2),
                          finished=finished, finish_rpm=round(finished * 60.0 / window_s, 2),
                          concurrency=concurrency, stale=stale)
            if include_event_rate:
                try:
                    event_row = con.execute(
                        "SELECT COUNT(*) FROM turn_events WHERE created_at>=? AND created_at<=?",
                        (since, until)).fetchone()
                    result["event_rpm"] = round(int(event_row[0] or 0) * 60.0 / window_s, 2)
                except sqlite3.Error:
                    result["warnings"].append("turn_events_unavailable")
        finally:
            con.close()
    except (sqlite3.Error, OSError, ValueError):
        result["warnings"].append("gateway_activity_unavailable")
    result["warnings"] = sorted(set(result["warnings"]))
    return result
def snapshot(limit=80, team_id=None, after=None, *, db_path=DEFAULT_DB, vector=None, profiles=None):
    """Read metadata only; limit 1..200, optional exact team filter and UTC after.

    Pass existing memory_vector/layers module objects for knowledge events; this
    module deliberately does not initialize or import their background workers.
    history=True iff after omitted. Frontend must baseline first successful fetch.
    Missing data produces warnings, never guessed events or raw exception text.
    """
    limit = max(1, min(MAX_LIMIT, int(limit)))
    if team_id and not _id(team_id):
        raise ValueError("team_id must be a bounded identifier")
    team_id = _id(team_id) if team_id else None
    if after is not None and not _time(after):
        raise ValueError("after must be a timezone-qualified ISO timestamp")
    cutoff = _time(after) if after else None
    warnings, events, card_teams = [], [], {}
    try:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=2)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA query_only=ON")
            events = _native(con, MAX_LIMIT, team_id, warnings)
            try:
                card_teams = {r["id"]: r["team_id"] for r in con.execute("SELECT id,team_id FROM identity_cards")}
            except sqlite3.Error:
                warnings.append("identity_attribution_unavailable")
        finally:
            con.close()
    except (sqlite3.Error, OSError, ValueError):
        warnings.append("gateway_metadata_unavailable")
    events.extend(_knowledge(vector, profiles, card_teams, warnings))
    valid = {e["event_id"]: e for e in events if e and (not team_id or e["team_id"] == team_id) and (not cutoff or e["at"] >= cutoff)}
    ordered = sorted(valid.values(), key=lambda e: (e["at"], e["event_id"]))
    return {"events": ordered[-limit:], "history": after is None, "bounded": True, "limit": limit,
            "truncated": len(ordered) > limit, "watermark": ordered[-1]["at"] if ordered else cutoff,
            "warnings": sorted(set(warnings)), "precision": {"team": "explicit_metadata_only", "jobs": "task_state_not_asset_update",
            "knowledge": "indexed_cards_and_effective_profile_metadata", "cursor": "inclusive_timestamp_overlap_not_durable_journal"}}
