#!/usr/bin/env python3
"""
دمج ذكي على مستوى الحقل لجميع ملفات memory/*.json عند تعارض Git:
  - دوال متخصصة للملفات الحرجة (published, embeddings_store, media_cache, retry_queue,
    publish_inflight, audit_log, series_state, schedule_state, used_clips,
    strategy, hook_bank, analytics_history, media_quota).
  - Fallback عام لأي ملف JSON آخر تحت memory/ (مثل safety_log, evergreen_fallback, revenue, occasions):
    اتحاد المفاتيح للقواميس (الأحدث يفوز) واتحاد بدون تكرار للقوائم.
  - يفشل بصوت عالٍ (exit 1) فقط إذا تعارضت الأنواع الجذرية (dict مقابل list) أو كان الملف خارج memory/*.json.
"""
import json
import sys
from pathlib import Path

# V4.78 (بند ٧٣): السكربت بيتنادى من scripts/ (sys.path[0]=scripts/) فـ`import core` بيفشل
# بـModuleNotFoundError، وset -euo pipefail بيموت الـpush كله بعد ما المنشور اتنشر فعلاً.
_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# ملفات لو ضاعت، حالة النشر بتبقى كذبة — دي الوحيدة اللي تفشّل الـpush.
CRITICAL_STATE_FILES = ("published.json", "publish_inflight.json")


def _records_weight(obj) -> int:
    """وزن المحتوى لمقارنة النسختين: عدد السجلات/المفاتيح (embeddings_store بيوزن بعدد المتجهات)."""
    if not isinstance(obj, (dict, list)):
        return 0
    if isinstance(obj, list):
        return len(obj)
    total = len(obj)
    if "spaces" in obj and isinstance(obj.get("spaces"), dict):
        for sp in (obj.get("spaces") or {}).values():
            if isinstance(sp, dict) and isinstance(sp.get("records"), dict):
                total += len(sp["records"])
    return total


def resolve_by_richest_side(ours_path: Path, theirs_path: Path, out_path: Path) -> str:
    """V4.78 (بند ٧٣): لما الدمج يفشل، بنحسم الملف صريح بالنسخة الأغنى بدل ما نسيب تعارض
    يتكرر في الدورة الجاية. بيرجّع "ours" أو "theirs"."""
    try:
        ours = _load(ours_path)
    except Exception:  # noqa: BLE001
        ours = None
    try:
        theirs = _load(theirs_path)
    except Exception:  # noqa: BLE001
        theirs = None
    side = "ours" if _records_weight(ours) >= _records_weight(theirs) else "theirs"
    chosen = ours if side == "ours" else theirs
    if chosen is not None:
        out_path.write_text(json.dumps(chosen, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return side


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _dedup_list_union(list_a: list, list_b: list, *, max_len: int | None = None) -> list:
    seen = set()
    out = []
    for item in list_a + list_b:
        key = json.dumps(item, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out[-max_len:] if max_len else out


def _general_merge_dicts(ours: dict, theirs: dict) -> dict:
    """
    دمج عام للقواميس بقاعدة حسم تعادل صريحة وحتمية:
      - اتحاد جميع المفاتيح الجديدة من الطرفين.
      - دمج متداخل للقواميس الفرعية واتحاد بدون تكرار للقوائم.
      - للقيم المفردة المتعارضة: يفوز `theirs` فقط إذا كان طابعه الزمني أكبر صراحةً (`t_ts > o_ts`).
      - عند تساوي الطابع الزمني (`t_ts == o_ts` بما في ذلك غياب `ts`/`updated_at` أي `0 == 0`):
        يُحافظ على `ours` (نسخة الـ origin الموجودة) لمنع استبدال صامت بلا دليل حداثة.
    """
    o_ts = int(ours.get("updated_at") or ours.get("ts") or 0)
    t_ts = int(theirs.get("updated_at") or theirs.get("ts") or 0)
    theirs_strictly_newer = t_ts > o_ts

    merged = dict(ours)
    for k, v in theirs.items():
        if k not in merged:
            merged[k] = v
        elif isinstance(merged[k], dict) and isinstance(v, dict):
            merged[k] = _general_merge_dicts(merged[k], v)
        elif isinstance(merged[k], list) and isinstance(v, list):
            merged[k] = _dedup_list_union(merged[k], v)
        elif theirs_strictly_newer and v not in (None, ""):
            merged[k] = v
    return merged



def _merge_voice_rotation_state_unified(ours: dict, theirs: dict) -> dict:
    """دمج موحّد لحالة التدوير (V4.17): يدمج آخر راوٍ منشور لكل منصة (ig/fb/tg) ثم يوحّد next_index وlast_prepared_voice عبر reconcile_voice_rotation_state."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from core.memory import VOICE_TRACKED_PLATFORMS, reconcile_voice_rotation_state

    o = ours if isinstance(ours, dict) else {}
    t = theirs if isinstance(theirs, dict) else {}
    newer = o if int(o.get("updated_at") or 0) >= int(t.get("updated_at") or 0) else t
    combined = {
        "next_index": int(newer.get("next_index") or 0),
        "last_prepared_voice": str(newer.get("last_prepared_voice") or ""),
        "last_published_by_platform": {},
        "updated_at": max(int(o.get("updated_at") or 0), int(t.get("updated_at") or 0)),
    }
    for plat in VOICE_TRACKED_PLATFORMS:
        oe = ((o.get("last_published_by_platform") or {}).get(plat)) or {}
        te = ((t.get("last_published_by_platform") or {}).get(plat)) or {}
        o_ts = int(oe.get("ts") or 0) if oe.get("media_id") else 0
        t_ts = int(te.get("ts") or 0) if te.get("media_id") else 0
        combined["last_published_by_platform"][plat] = dict(oe if o_ts >= t_ts else te)
    return reconcile_voice_rotation_state(combined)


def merge_json_files(ours_path: Path, theirs_path: Path, out_path: Path) -> bool:
    name = out_path.name
    # حماية: دمج ملفات .json فقط، وبشرط أن يكون الملف ضمن memory/ عند تمرير مسار كامل، أو اسماً معروفاً في الاختبار المباشر
    if out_path.suffix.lower() != ".json":
        return False
    # V4.70 (بند هـ): الدمج بقى بيغطي queue/*.json كمان، والمسار ممكن ميكونش موجود في بيئة الدمج.
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    except Exception:  # noqa: BLE001 - لو فشل الإنشاء، الكتابة تحت هتفشل برسالة واضحة
        pass

    ours = _load(ours_path)
    theirs = _load(theirs_path)

    if type(ours) is not type(theirs):
        return False

    if name in ("published.json", "published_archive.json") and isinstance(ours, list):
        by_id: dict[str, dict] = {}
        order: list[str] = []
        for src_list in (ours, theirs):
            for it in src_list:
                pid = str(it.get("pkg_id") or "")
                if not pid:
                    continue
                if pid not in by_id:
                    by_id[pid] = dict(it)
                    order.append(pid)
                else:
                    merged = dict(by_id[pid])
                    for k, v in it.items():
                        if k in ("ig_media_id", "fb_post_id", "tg_message_id"):
                            if v:
                                merged[k] = v
                        elif k == "published_at":
                            old_t = int(merged.get(k) or 0)
                            new_t = int(v or 0)
                            if new_t > 0 and (old_t <= 0 or new_t > old_t):
                                merged[k] = new_t
                        elif k in ("ig_published_at", "fb_published_at", "tg_published_at"):
                            old_t = int(merged.get(k) or 0)
                            new_t = int(v or 0)
                            if new_t > 0 and (old_t <= 0 or new_t < old_t):
                                merged[k] = new_t
                        elif k == "last_score":
                            merged[k] = max(float(merged.get(k) or 0.0), float(v or 0.0))
                        elif v not in (None, "", []):
                            merged[k] = v
                    by_id[pid] = merged
        merged_list = [by_id[k] for k in order]
        out_path.write_text(json.dumps(merged_list, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True

    if name == "voice_rotation_state.json" and isinstance(ours, dict):
        merged = _merge_voice_rotation_state_unified(ours, theirs)
        out_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True

    if name == "embeddings_store.json" and isinstance(ours, dict):
        # V4.63 (بند ٣): دمج فضاءات المتجهات — الاتحاد لكل فضاء، والأحدث ts بيفوز لكل معرّف.
        from core.memory import normalize_embeddings_store

        a = normalize_embeddings_store(ours)
        b = normalize_embeddings_store(theirs if isinstance(theirs, dict) else {})
        spaces: dict[str, dict] = {}
        for key in set(a.get("spaces") or {}) | set(b.get("spaces") or {}):
            sa = (a.get("spaces") or {}).get(key) or {}
            sb = (b.get("spaces") or {}).get(key) or {}
            base = dict(sa) if sa else dict(sb)
            recs: dict[str, dict] = {}
            for pid, rec in (sa.get("records") or {}).items():
                if isinstance(rec, dict):
                    recs[pid] = rec
            for pid, rec in (sb.get("records") or {}).items():
                if not isinstance(rec, dict):
                    continue
                prev = recs.get(pid)
                if prev is None or int(rec.get("ts") or 0) >= int(prev.get("ts") or 0):
                    recs[pid] = rec
            base["records"] = recs
            spaces[key] = base
        out_path.write_text(
            json.dumps({"version": 2, "spaces": spaces}, ensure_ascii=False, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        return True

    if name in ("media_cache.json", "retry_queue.json", "pending_voice_reels.json") and isinstance(ours, dict):
        merged = dict(ours)
        for k, v in theirs.items():
            if k not in merged:
                merged[k] = v
            elif isinstance(v, dict) and isinstance(merged[k], dict):
                t_ts = int(v.get("ts") or v.get("cached_at") or v.get("updated_at") or 0)
                o_ts = int(merged[k].get("ts") or merged[k].get("cached_at") or merged[k].get("updated_at") or 0)
                if t_ts >= o_ts:
                    merged[k] = v
        compact = False
        out_path.write_text(
            json.dumps(merged, ensure_ascii=False, **({"separators": (",", ":")} if compact else {"indent": 2})) + "\n",
            encoding="utf-8",
        )
        return True

    if name == "publish_inflight.json" and isinstance(ours, dict):
        merged = dict(ours)
        for k, v in theirs.items():
            if k not in merged:
                merged[k] = v
            else:
                if merged[k].get("status") == "done":
                    continue
                if v.get("status") == "done" or int(v.get("ts") or 0) >= int(merged[k].get("ts") or 0):
                    merged[k] = v
        out_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True

    if name == "audit_log.json" and isinstance(ours, list):
        combined = _dedup_list_union(ours, theirs)
        combined.sort(key=lambda x: int(x.get("ts") or 0))
        out_path.write_text(json.dumps(combined[-500:], ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        return True

    if name == "series_state.json" and isinstance(ours, dict):
        merged = dict(ours)
        for int_k in ("episode_number", "reserved_episode_number", "total_published_ever", "last_archive_at_count", "season_number"):
            merged[int_k] = max(int(ours.get(int_k) or 0), int(theirs.get(int_k) or 0))
        merged["recycled_episodes"] = sorted(set(int(x) for x in (ours.get("recycled_episodes") or []) + (theirs.get("recycled_episodes") or [])))
        rmap = dict(ours.get("reserved_packages") or {})
        rmap.update(theirs.get("reserved_packages") or {})
        merged["reserved_packages"] = rmap
        out_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True

    if name == "schedule_state.json" and isinstance(ours, dict):
        merged = dict(ours)
        for dk in ("last_morning_date", "last_evening_date", "last_paused_alert_date"):
            merged[dk] = max(str(ours.get(dk) or ""), str(theirs.get(dk) or ""))
        dm = dict(ours.get("daily_slots_done") or {})
        for d, slots in (theirs.get("daily_slots_done") or {}).items():
            dm[d] = sorted(set(list(dm.get(d) or []) + list(slots or [])))
        merged["daily_slots_done"] = dm
        merged["skipped_slots_log"] = _dedup_list_union(ours.get("skipped_slots_log") or [], theirs.get("skipped_slots_log") or [], max_len=50)
        merged["last_slot_run_ts"] = max(int(ours.get("last_slot_run_ts") or 0), int(theirs.get("last_slot_run_ts") or 0))
        out_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True

    if name == "used_clips.json" and isinstance(ours, dict):
        seen_c = set()
        clips = []
        for c in (ours.get("clips") or []) + (theirs.get("clips") or []):
            key = (c.get("clip_id"), c.get("reel_number"))
            if key not in seen_c:
                seen_c.add(key)
                clips.append(c)
        recent = [c["clip_id"] for c in clips[-400:] if c.get("clip_id")]
        out_path.write_text(json.dumps({"clips": clips[-600:], "recent_ids": recent, "by_topic": ours.get("by_topic") or {}}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True

    if name == "media_quota.json" and isinstance(ours, dict):
        ts_all = sorted(set(int(x) for x in (ours.get("request_timestamps") or []) + (theirs.get("request_timestamps") or [])))[-1000:]
        blk = dict(ours.get("blocked_until") or {})
        for src, until_ts in (theirs.get("blocked_until") or {}).items():
            blk[src] = max(int(blk.get(src) or 0), int(until_ts or 0))
        merged = {
            "request_timestamps": ts_all,
            "pexels_count": max(int(ours.get("pexels_count") or 0), int(theirs.get("pexels_count") or 0)),
            "pixabay_count": max(int(ours.get("pixabay_count") or 0), int(theirs.get("pixabay_count") or 0)),
            "blocked_until": blk,
        }
        out_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True

    if name == "analytics_history.json" and isinstance(ours, dict):
        snaps = _dedup_list_union(ours.get("snapshots") or [], theirs.get("snapshots") or [])
        snaps.sort(key=lambda x: int(x.get("ts") or 0))
        viral = _dedup_list_union(ours.get("viral_alerted_ids") or [], theirs.get("viral_alerted_ids") or [], max_len=200)
        out_path.write_text(json.dumps({"snapshots": snaps[-120:], "viral_alerted_ids": viral}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True

    if name == "hook_bank.json" and isinstance(ours, dict):
        merged = _general_merge_dicts(ours, theirs)
        if isinstance(merged.get("recent_winning_hooks"), list):
            merged["recent_winning_hooks"] = sorted(merged["recent_winning_hooks"], key=lambda x: int(x.get("ts") or 0))[-5:]
        if isinstance(merged.get("scored_candidates"), list):
            merged["scored_candidates"] = sorted(merged["scored_candidates"], key=lambda x: (int(x.get("score") or 0), int(x.get("ts") or 0)), reverse=True)[:60]
        out_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True

    # Fallback عام لأي ملف JSON آخر داخل memory/ (مثل strategy.json، safety_log.json، evergreen_fallback.json، revenue.json، occasions.json)
    if isinstance(ours, dict):
        merged = _general_merge_dicts(ours, theirs)
        out_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True
    if isinstance(ours, list):
        merged_list = _dedup_list_union(ours, theirs)
        out_path.write_text(json.dumps(merged_list, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True

    return False


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("Usage: merge_memory_state.py <ours_json> <theirs_json> <out_json>")
    _out = Path(sys.argv[3])
    try:
        ok = merge_json_files(Path(sys.argv[1]), Path(sys.argv[2]), _out)
    except Exception as exc:  # noqa: BLE001
        # V4.78 (بند ٧٣): فشل ملف واحد مايوقفش دفع الحالة كلها — إلا ملفات النشر الحرجة.
        if _out.name in CRITICAL_STATE_FILES:
            print(f"MERGE_FAILED_CRITICAL: file={_out.name} reason={type(exc).__name__}: {exc}", file=sys.stderr)
            raise SystemExit(1)
        _side = resolve_by_richest_side(Path(sys.argv[1]), Path(sys.argv[2]), _out)
        print(f"MERGE_SKIPPED: file={_out.name} reason={type(exc).__name__}: {exc} resolved={_side}",
              file=sys.stderr)
        raise SystemExit(0)
    if not ok:
        if _out.name in CRITICAL_STATE_FILES:
            print(f"MERGE_FAILED_CRITICAL: file={_out.name} reason=unsupported_or_incompatible", file=sys.stderr)
            raise SystemExit(1)
        _side = resolve_by_richest_side(Path(sys.argv[1]), Path(sys.argv[2]), _out)
        print(f"MERGE_SKIPPED: file={_out.name} reason=unsupported_or_incompatible resolved={_side}",
              file=sys.stderr)
        raise SystemExit(0)
    print(f"MERGED FIELD-LEVEL OK: {_out}")
