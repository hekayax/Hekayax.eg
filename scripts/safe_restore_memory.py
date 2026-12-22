#!/usr/bin/env python3
"""
استرجاع آمن ومراجع للفروق لملفات `memory/` من النسخة الاحتياطية (V4.11):
  - يقارن دليل النشر لكل منصة على حدة (`ig_media_id`, `fb_post_id`, `publish_inflight.json`) حتى لنفس الحزمة (`pkg_id`).
  - يرفض الاسترجاع العادي عند فقد أي دليل نجاح مؤكّد على منصة أو سجلات أحدث، ويعرض الفرق (`lost_platform_evidence`).
  - يحافظ في وضع الدمج (`--merge-newer`) على دليل النجاح ومعرّف المنشور لكل منصة وعلى `retry_queue.json` و`publish_inflight.json`.
  - يرفض أي معرّفين متعارضين لنفس المنصة (`unresolvable_conflict`) دون تعديل أي ملف.
"""
import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.memory import validate_published_record


def _load_valid_published(mem_dir: Path) -> tuple[bool, list[dict], str]:
    pub_p = mem_dir / "published.json"
    if not pub_p.exists():
        return False, [], "published.json غير موجود"
    try:
        data = json.loads(pub_p.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, [], f"JSON تالف في published.json: {exc}"
    if not isinstance(data, list):
        return False, [], f"جذر published.json ليس قائمة ({type(data).__name__})"
    for idx, rec in enumerate(data):
        ok, err = validate_published_record(rec, idx)
        if not ok:
            return False, [], err
    return True, data, "OK"


def _check_snapshot_coherence(snap_dir: Path) -> tuple[bool, str]:
    json_files = sorted(snap_dir.glob("*.json"))
    if not json_files:
        return False, "النسخة الاحتياطية فارغة ولا تحتوي ملفات JSON."
    for jf in json_files:
        try:
            json.loads(jf.read_text(encoding="utf-8"))
        except Exception as exc:
            return False, f"ملف JSON تالف داخل النسخة الاحتياطية ({jf.name}): {exc}"

    ok_pub, pub_list, pub_err = _load_valid_published(snap_dir)
    if not ok_pub:
        return False, f"فشل التحقق من published.json في النسخة الاحتياطية: {pub_err}"
    pub_ids = {str(it["pkg_id"]) for it in pub_list}

    ser_p = snap_dir / "series_state.json"
    if ser_p.exists():
        ser = json.loads(ser_p.read_text(encoding="utf-8"))
        if not isinstance(ser, dict):
            return False, "series_state.json في النسخة الاحتياطية ليس dict."
        tot_ev = int(ser.get("total_published_ever") or 0)
        if tot_ev > 0 and len(pub_list) == 0:
            return False, f"تضارب لقطات في النسخة الاحتياطية: series_state.total_published_ever={tot_ev} بينما published.json فارغ!"
        if len(pub_list) > 0 and tot_ev < len(pub_list) and tot_ev > 0:
            return False, f"تضارب لقطات في النسخة الاحتياطية: published.json ({len(pub_list)}) أكبر من series_state.total_published_ever ({tot_ev})!"

    known_idea_ids = set(pub_ids)
    ir_p = snap_dir / "idea_registry.json"
    if ir_p.exists():
        ir_list = json.loads(ir_p.read_text(encoding="utf-8"))
        if not isinstance(ir_list, list):
            return False, "idea_registry.json في النسخة الاحتياطية ليس list."
        for it in ir_list:
            if isinstance(it, dict) and it.get("pkg_id"):
                known_idea_ids.add(str(it["pkg_id"]))

    emb_p = snap_dir / "embeddings_store.json"
    if emb_p.exists():
        emb = json.loads(emb_p.read_text(encoding="utf-8"))
        if not isinstance(emb, dict):
            return False, "embeddings_store.json في النسخة الاحتياطية ليس dict."
        # V4.63 (بند ٣): المخزن ممكن يكون صيغة v2 (فضاءات) — المعرّفات جوّه spaces[..].records.
        try:
            from core.memory import normalize_embeddings_store

            _norm = normalize_embeddings_store(emb)
            _emb_ids = set()
            for _sp in (_norm.get("spaces") or {}).values():
                _emb_ids |= set((_sp.get("records") or {}).keys())
        except Exception:
            _emb_ids = set(emb.keys())
        orphan_emb = _emb_ids - known_idea_ids
        if orphan_emb:
            return False, f"تضارب لقطات في النسخة الاحتياطية: embeddings_store يحتوي {len(orphan_emb)} معرّفاً غير موجود في published.json/idea_registry.json ({sorted(orphan_emb)[:3]})!"
    return True, "COHERENT"




def _merge_idea_registry_and_archive(
    bak_reg: list,
    cur_reg: list,
    bak_arch: list,
    cur_arch: list,
) -> tuple[list[dict], list[dict]]:
    """
    يدمج سجل الأفكار النشط (`idea_registry.json`) والأرشيف الفهرسي (`idea_archive_index.json`) دون فقد أي فكرة:
      - يحتفظ بكل الأفكار الأحدث (بما فيها غير المنشورة `pending_review` و`rejected` بعد النسخة الاحتياطية).
      - يدمج حسب `pkg_id` (أو `full_hash`) مع الاحتفاظ بأحدث `updated_at` وبصمات الفكرة الكاملة.
      - لو تجاوز المدمج سقف 500، يرحّل الزائد تلقائياً إلى `idea_archive_index.json` بلا فقد!
    """
    from core.memory import _compact_idea_fingerprint

    by_key: dict[str, dict] = {}
    order: list[str] = []

    def _add_reg(items: list):
        for it in items:
            if not isinstance(it, dict):
                continue
            k = str(it.get("pkg_id") or it.get("full_hash") or it.get("title") or "").strip()
            if not k:
                continue
            if k not in by_key:
                by_key[k] = dict(it)
                order.append(k)
            else:
                prev = by_key[k]
                p_ts = int(prev.get("updated_at") or prev.get("created_at") or 0)
                c_ts = int(it.get("updated_at") or it.get("created_at") or 0)
                newer = dict(it if c_ts >= p_ts else prev)
                older = prev if c_ts >= p_ts else it
                for fk in ("title", "core_concept", "full_hash", "title_hash", "concept_hash", "toks", "pillar", "format"):
                    if not newer.get(fk) and older.get(fk):
                        newer[fk] = older[fk]
                by_key[k] = newer

    _add_reg(bak_reg if isinstance(bak_reg, list) else [])
    _add_reg(cur_reg if isinstance(cur_reg, list) else [])

    merged_reg = [by_key[k] for k in order]
    merged_reg.sort(key=lambda x: int(x.get("updated_at") or x.get("created_at") or 0))
    overflow: list[dict] = []
    if len(merged_reg) > 500:
        overflow = merged_reg[:-500]
        merged_reg = merged_reg[-500:]

    arch_by_key: dict[str, dict] = {}
    arch_order: list[str] = []

    def _add_arch(items: list):
        for a in items:
            if not isinstance(a, dict):
                continue
            ak = str(a.get("id") or a.get("h") or "").strip()
            if not ak:
                continue
            if ak not in arch_by_key:
                arch_order.append(ak)
                arch_by_key[ak] = dict(a)
            else:
                merged_a = dict(arch_by_key[ak])
                for fk, fv in a.items():
                    if fv not in (None, "", []):
                        merged_a[fk] = fv
                arch_by_key[ak] = merged_a

    _add_arch(bak_arch if isinstance(bak_arch, list) else [])
    _add_arch(cur_arch if isinstance(cur_arch, list) else [])
    _add_arch([_compact_idea_fingerprint(x) for x in overflow])
    return merged_reg, [arch_by_key[k] for k in arch_order]


def _merge_embeddings_store(bak_emb: dict, cur_emb: dict) -> dict:
    """V4.63 (بند ٣): دمج على مستوى الفضاءات (provider:model:dim) — سجل الحالي يفوز لو أحدث،
    وفضاء موجود في جهة واحدة بيفضل موجود بكل سجلاته. مستحيل فضاء يمسح فضاء تاني."""
    from core.memory import normalize_embeddings_store

    bak = normalize_embeddings_store(bak_emb)
    cur = normalize_embeddings_store(cur_emb)
    merged_spaces: dict[str, dict] = {}
    for key in set((bak.get("spaces") or {})) | set((cur.get("spaces") or {})):
        b_sp = (bak.get("spaces") or {}).get(key) or {}
        c_sp = (cur.get("spaces") or {}).get(key) or {}
        base = dict(b_sp) if b_sp else dict(c_sp)
        records: dict[str, dict] = {}
        for pid, rec in ((b_sp.get("records") or {})).items():
            if isinstance(rec, dict):
                records[pid] = rec
        for pid, rec in ((c_sp.get("records") or {})).items():
            if not isinstance(rec, dict):
                continue
            prev = records.get(pid)
            if prev is None or int(rec.get("ts") or 0) >= int(prev.get("ts") or 0):
                records[pid] = rec
        base["records"] = records
        base["model"] = str(c_sp.get("model") or b_sp.get("model") or base.get("model") or "")
        base["dim"] = int(c_sp.get("dim") or b_sp.get("dim") or base.get("dim") or 0)
        base["updated_at"] = max(int(b_sp.get("updated_at") or 0), int(c_sp.get("updated_at") or 0))
        merged_spaces[key] = base
    return {"version": 2, "spaces": merged_spaces}



def _merge_voice_rotation_state(bak_v: dict, cur_v: dict) -> dict:
    """يدمج حالة التدوير بين الأصوات الأربعة وسجل آخر راوٍ منشور فعلياً لكل منصة (ig/fb/tg) ثم يوحّد next_index وlast_prepared_voice (V4.17)."""
    from core.memory import VOICE_TRACKED_PLATFORMS, reconcile_voice_rotation_state

    b = bak_v if isinstance(bak_v, dict) else {}
    c = cur_v if isinstance(cur_v, dict) else {}
    newer = c if int(c.get("updated_at") or 0) >= int(b.get("updated_at") or 0) else b
    combined = {
        "next_index": int(newer.get("next_index") or 0),
        "last_prepared_voice": str(newer.get("last_prepared_voice") or ""),
        "last_published_by_platform": {},
        "updated_at": max(int(b.get("updated_at") or 0), int(c.get("updated_at") or 0)),
    }
    for plat in VOICE_TRACKED_PLATFORMS:
        be = ((b.get("last_published_by_platform") or {}).get(plat)) or {}
        ce = ((c.get("last_published_by_platform") or {}).get(plat)) or {}
        b_ts = int(be.get("ts") or 0) if be.get("media_id") else 0
        c_ts = int(ce.get("ts") or 0) if ce.get("media_id") else 0
        combined["last_published_by_platform"][plat] = dict(ce if c_ts >= b_ts else be)
    return reconcile_voice_rotation_state(combined)


def _merge_retry_queues(bak_q: dict, cur_q: dict) -> dict:
    merged = dict(bak_q) if isinstance(bak_q, dict) else {}
    if isinstance(cur_q, dict):
        for k, v in cur_q.items():
            if not isinstance(v, dict):
                continue
            if k not in merged or int(v.get("updated_at") or 0) >= int(merged[k].get("updated_at") or 0):
                merged[k] = v
    return merged


def _merge_publish_inflight(bak_lk: dict, cur_lk: dict) -> tuple[bool, dict, list[str], list[dict]]:
    merged = dict(bak_lk) if isinstance(bak_lk, dict) else {}
    conflicts: list[str] = []
    lost_inflight_done: list[dict] = []
    if isinstance(cur_lk, dict):
        for k, cv in cur_lk.items():
            if not isinstance(cv, dict):
                continue
            if k not in merged:
                merged[k] = cv
                if cv.get("status") == "done" and str(cv.get("media_id") or "").strip():
                    parts = k.split(":", 1)
                    lost_inflight_done.append({"source": "publish_inflight.json", "pkg_id": parts[0], "platform": parts[1] if len(parts) > 1 else "", "current_id": str(cv.get("media_id") or ""), "backup_id": ""})
                continue
            bv = merged[k] if isinstance(merged[k], dict) else {}
            b_st, c_st = bv.get("status"), cv.get("status")
            b_mid, c_mid = str(bv.get("media_id") or "").strip(), str(cv.get("media_id") or "").strip()
            if b_st == "done" and c_st == "done":
                if b_mid and c_mid and b_mid != c_mid:
                    conflicts.append(f"تعارض publish_inflight للمفتاح {k}: backup media_id={b_mid} != current media_id={c_mid}")
                    continue
                chosen = dict(cv if int(cv.get("ts") or 0) >= int(bv.get("ts") or 0) else bv)
                chosen["media_id"] = c_mid or b_mid
                merged[k] = chosen
                if c_mid and not b_mid:
                    parts = k.split(":", 1)
                    lost_inflight_done.append({"source": "publish_inflight.json", "pkg_id": parts[0], "platform": parts[1] if len(parts) > 1 else "", "current_id": c_mid, "backup_id": ""})
            elif c_st == "done" and b_st != "done":
                parts = k.split(":", 1)
                lost_inflight_done.append({"source": "publish_inflight.json", "pkg_id": parts[0], "platform": parts[1] if len(parts) > 1 else "", "current_id": c_mid, "backup_id": b_mid})
                merged[k] = cv
            elif c_st in ("in_progress", "uncertain"):
                merged[k] = bv if b_st == "done" else cv
    return len(conflicts) == 0, merged, conflicts, lost_inflight_done


def _compare_published_platform_evidence(bak_pub: list[dict], cur_pub: list[dict]) -> tuple[list[str], list[dict]]:
    bak_map = {str(it["pkg_id"]): it for it in bak_pub}
    conflicts: list[str] = []
    lost_evidence: list[dict] = []

    for cur_it in cur_pub:
        pid = str(cur_it["pkg_id"])
        bak_it = bak_map.get(pid)
        if bak_it is None:
            for plat, fkey in (("ig", "ig_media_id"), ("fb", "fb_post_id")):
                cv = str(cur_it.get(fkey) or "").strip()
                if cv:
                    lost_evidence.append({"source": "published.json", "pkg_id": pid, "platform": plat, "current_id": cv, "backup_id": "", "same_pkg_in_backup": False})
            continue

        bv_fmt = str(bak_it.get("format") or "").strip()
        cv_fmt = str(cur_it.get("format") or "").strip()
        if bv_fmt and cv_fmt and bv_fmt != cv_fmt:
            conflicts.append(f"تعارض published.json لـ {pid} في format: backup={bv_fmt!r} != current={cv_fmt!r}")

        for plat, fkey in (("ig", "ig_media_id"), ("fb", "fb_post_id")):
            bv = str(bak_it.get(fkey) or "").strip()
            cv = str(cur_it.get(fkey) or "").strip()
            if bv and cv and bv != cv:
                conflicts.append(f"تعارض published.json لـ {pid} على منصة {plat.upper()} ({fkey}): backup={bv!r} != current={cv!r}")
            elif cv and not bv:
                lost_evidence.append({"source": "published.json", "pkg_id": pid, "platform": plat, "current_id": cv, "backup_id": "", "same_pkg_in_backup": True})
    return conflicts, lost_evidence


def preview_restore_diff(backup_dir: Path, current_dir: Path) -> dict:
    ok_coh, coh_msg = _check_snapshot_coherence(backup_dir)
    if not ok_coh:
        return {"ok": False, "status": "backup_inconsistent", "reason": coh_msg, "conflicts": [coh_msg], "lost_platform_evidence": []}

    _, bak_pub, _ = _load_valid_published(backup_dir)
    cur_ok, cur_pub, cur_err = _load_valid_published(current_dir)

    bak_files = {p.name for p in backup_dir.glob("*.json")}
    cur_files = {p.name for p in current_dir.glob("*.json")} if current_dir.exists() else set()
    live_only_files = sorted(cur_files - bak_files)

    bak_ids = {str(it["pkg_id"]) for it in bak_pub}
    cur_ids = {str(it["pkg_id"]) for it in cur_pub} if cur_ok else set()
    newer_missing_ids = sorted(cur_ids - bak_ids)
    restorable_missing_ids = sorted(bak_ids - cur_ids)

    conflicts: list[str] = []
    lost_platform_evidence: list[dict] = []
    if cur_ok:
        pub_conf, pub_lost = _compare_published_platform_evidence(bak_pub, cur_pub)
        conflicts.extend(pub_conf)
        lost_platform_evidence.extend(pub_lost)

    bak_lk = json.loads((backup_dir / "publish_inflight.json").read_text(encoding="utf-8")) if (backup_dir / "publish_inflight.json").exists() else {}
    cur_lk = {}
    if (current_dir / "publish_inflight.json").exists():
        try:
            cur_lk = json.loads((current_dir / "publish_inflight.json").read_text(encoding="utf-8"))
        except Exception:
            cur_lk = {}
    ok_lk, _, lk_conflicts, lk_lost = _merge_publish_inflight(bak_lk, cur_lk)
    if not ok_lk:
        conflicts.extend(lk_conflicts)
    seen_ev = {(e["pkg_id"], e["platform"], e["current_id"]) for e in lost_platform_evidence}
    for e in lk_lost:
        k = (e["pkg_id"], e["platform"], e["current_id"])
        if k not in seen_ev:
            seen_ev.add(k)
            lost_platform_evidence.append(e)

    for fname in sorted(bak_files & cur_files):
        if fname == "published.json" and not cur_ok:
            continue
        try:
            b_obj = json.loads((backup_dir / fname).read_text(encoding="utf-8"))
            c_obj = json.loads((current_dir / fname).read_text(encoding="utf-8"))
            if type(b_obj) is not type(c_obj):
                conflicts.append(f"تعارض نوع جذري في {fname}: backup={type(b_obj).__name__} != current={type(c_obj).__name__}")
        except Exception:
            pass

    bak_max_ts = max((float(it.get("published_at") or 0) for it in bak_pub), default=0.0)
    cur_max_ts = max((float(it.get("published_at") or 0) for it in cur_pub), default=0.0) if cur_ok else 0.0
    would_lose_evidence = bool(lost_platform_evidence)
    would_lose_newer = bool(cur_ok and (newer_missing_ids or cur_max_ts > bak_max_ts))
    normal_restore_allowed = (len(conflicts) == 0) and (not would_lose_evidence) and (not would_lose_newer)

    if conflicts:
        prev_status = "conflict"
        prev_reason = "تعارض معرّفات أو بنية يمنع الاسترجاع والدمج حتى المراجعة اليدوية."
    elif would_lose_evidence:
        prev_status = "blocked_normal_restore_loses_evidence"
        prev_reason = "الاسترجاع العادي سيُرفض لمنع فقد دليل نشر مؤكّد على منصة — استخدم --merge-newer للاحتفاظ بالدليل."
    elif would_lose_newer:
        prev_status = "blocked_normal_restore_older_backup"
        prev_reason = "الاسترجاع العادي سيُرفض لأن النسخة الاحتياطية أقدم من الحالة الحالية — استخدم --merge-newer للاحتفاظ بالسجلات الأحدث."
    else:
        prev_status = "ready"
        prev_reason = "جاهز للاسترجاع العادي دون فقد أدلة نشر أو سجلات أحدث."

    # رصد الأفكار الأحدث (بما فيها غير المنشورة) والمتجهات الدلالية الأحدث في الحالة الحالية
    bak_ir_ids: set[str] = set()
    if (backup_dir / "idea_registry.json").exists():
        try:
            for it in json.loads((backup_dir / "idea_registry.json").read_text(encoding="utf-8")):
                if isinstance(it, dict) and it.get("pkg_id"):
                    bak_ir_ids.add(str(it["pkg_id"]))
        except Exception:
            pass
    cur_ir_ids: set[str] = set()
    if (current_dir / "idea_registry.json").exists():
        try:
            for it in json.loads((current_dir / "idea_registry.json").read_text(encoding="utf-8")):
                if isinstance(it, dict) and it.get("pkg_id"):
                    cur_ir_ids.add(str(it["pkg_id"]))
        except Exception:
            pass
    newer_idea_ids = sorted(cur_ir_ids - bak_ir_ids)

    bak_emb_ids = set()
    if (backup_dir / "embeddings_store.json").exists():
        try:
            be = json.loads((backup_dir / "embeddings_store.json").read_text(encoding="utf-8"))
            if isinstance(be, dict):
                bak_emb_ids = set(be.keys())
        except Exception:
            pass
    cur_emb_ids = set()
    if (current_dir / "embeddings_store.json").exists():
        try:
            ce = json.loads((current_dir / "embeddings_store.json").read_text(encoding="utf-8"))
            if isinstance(ce, dict):
                cur_emb_ids = set(ce.keys())
        except Exception:
            pass
    newer_embedding_ids = sorted(cur_emb_ids - bak_emb_ids)

    paused_p = current_dir / "paused.flag"
    return {
        "ok": normal_restore_allowed,
        "status": prev_status,
        "reason": prev_reason,
        "normal_restore_allowed": normal_restore_allowed,
        "merge_restore_allowed": len(conflicts) == 0,
        "paused_flag_preserved": paused_p.exists(),
        "current_published_valid": cur_ok,
        "current_published_error": "" if cur_ok else cur_err,
        "backup_count": len(bak_pub),
        "current_count": len(cur_pub) if cur_ok else 0,
        "newer_missing_ids": newer_missing_ids,
        "newer_idea_ids": newer_idea_ids,
        "newer_embedding_ids": newer_embedding_ids,
        "restorable_missing_ids": restorable_missing_ids,
        "lost_platform_evidence": lost_platform_evidence,
        "live_only_preserved_files": live_only_files,
        "backup_files": sorted(bak_files),
        "conflicts": conflicts,
    }


def safe_restore_memory(backup_dir: Path, current_dir: Path, *, allow_downgrade: bool = False, merge_newer: bool = False) -> dict:
    diff = preview_restore_diff(backup_dir, current_dir)
    if diff["status"] == "backup_inconsistent":
        return {"ok": False, "status": "backup_inconsistent", "reason": diff["reason"], "diff": diff}
    if diff["conflicts"]:
        return {
            "ok": False,
            "status": "unresolvable_conflict",
            "conflicts": diff["conflicts"],
            "diff": diff,
            "reason": "تم رفض الاسترجاع لوجود تعارض معرّفات/بنية يتطلب مراجعة يدوية دون تعديل الحالة: " + " | ".join(diff["conflicts"][:3]),
        }

    _, bak_pub, _ = _load_valid_published(backup_dir)
    cur_ok, cur_pub, _ = _load_valid_published(current_dir)
    bak_max_ts = max((float(it.get("published_at") or 0) for it in bak_pub), default=0.0)
    cur_max_ts = max((float(it.get("published_at") or 0) for it in cur_pub), default=0.0) if cur_ok else 0.0
    newer_missing_ids = diff["newer_missing_ids"]
    lost_evidence = diff["lost_platform_evidence"]

    if not allow_downgrade and not merge_newer and (lost_evidence or (cur_ok and (newer_missing_ids or cur_max_ts > bak_max_ts))):
        status_code = "backup_loses_publish_evidence" if (lost_evidence and not newer_missing_ids) else "backup_older_than_current"
        return {
            "ok": False,
            "status": status_code,
            "newer_missing_ids": newer_missing_ids,
            "lost_platform_evidence": lost_evidence,
            "current_count": len(cur_pub) if cur_ok else 0,
            "backup_count": len(bak_pub),
        "paused_flag_preserved": (current_dir / "paused.flag").exists(),
            "current_max_ts": cur_max_ts,
            "backup_max_ts": bak_max_ts,
            "diff": diff,
            "reason": (
                f"تم رفض الاسترجاع العادي لمنع مسح دليل نشر مؤكّد أو سجلات أحدث "
                f"(أدلة منصات ستُفقد={len(lost_evidence)}، سجلات أحدث={newer_missing_ids[:5]}). "
                f"استخدم --merge-newer للحفاظ على أدلة النشر ومعرّفات المنصات أو --allow-downgrade عمداً."
            ),
        }

    current_dir.mkdir(parents=True, exist_ok=True)

    cur_vrot = {}
    if (current_dir / "voice_rotation_state.json").exists():
        try:
            cur_vrot = json.loads((current_dir / "voice_rotation_state.json").read_text(encoding="utf-8"))
        except Exception:
            cur_vrot = {}
    bak_vrot = json.loads((backup_dir / "voice_rotation_state.json").read_text(encoding="utf-8")) if (backup_dir / "voice_rotation_state.json").exists() else {}
    merged_vrot = _merge_voice_rotation_state(bak_vrot, cur_vrot)

    cur_pvr = {}
    if (current_dir / "pending_voice_reels.json").exists():
        try:
            cur_pvr = json.loads((current_dir / "pending_voice_reels.json").read_text(encoding="utf-8"))
        except Exception:
            cur_pvr = {}
    bak_pvr = json.loads((backup_dir / "pending_voice_reels.json").read_text(encoding="utf-8")) if (backup_dir / "pending_voice_reels.json").exists() else {}
    merged_pvr = _merge_retry_queues(bak_pvr, cur_pvr)

    cur_rq = {}
    if (current_dir / "retry_queue.json").exists():
        try:
            cur_rq = json.loads((current_dir / "retry_queue.json").read_text(encoding="utf-8"))
        except Exception:
            cur_rq = {}
    bak_rq = json.loads((backup_dir / "retry_queue.json").read_text(encoding="utf-8")) if (backup_dir / "retry_queue.json").exists() else {}
    merged_rq = _merge_retry_queues(bak_rq, cur_rq)

    cur_lk = {}
    if (current_dir / "publish_inflight.json").exists():
        try:
            cur_lk = json.loads((current_dir / "publish_inflight.json").read_text(encoding="utf-8"))
        except Exception:
            cur_lk = {}
    bak_lk = json.loads((backup_dir / "publish_inflight.json").read_text(encoding="utf-8")) if (backup_dir / "publish_inflight.json").exists() else {}
    _, merged_lk, _, _ = _merge_publish_inflight(bak_lk, cur_lk)

    # قراءة سجل الأفكار والأرشيف والمتجهات الدلالية الحالية قبل التطبيق لدمجها عند merge_newer=True (V4.14)
    def _safe_load_json(p: Path, default):
        if not p.exists():
            return default
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return default

    cur_reg = _safe_load_json(current_dir / "idea_registry.json", [])
    bak_reg = _safe_load_json(backup_dir / "idea_registry.json", [])
    cur_pub_arch = _safe_load_json(current_dir / "published_archive.json", [])
    bak_pub_arch = _safe_load_json(backup_dir / "published_archive.json", [])
    cur_arch = _safe_load_json(current_dir / "idea_archive_index.json", [])
    bak_arch = _safe_load_json(backup_dir / "idea_archive_index.json", [])
    cur_emb = _safe_load_json(current_dir / "embeddings_store.json", {})
    bak_emb = _safe_load_json(backup_dir / "embeddings_store.json", {})

    restored_files: list[str] = []
    merged_files: list[str] = []
    skip_direct_copy = {"retry_queue.json", "publish_inflight.json", "pending_voice_reels.json", "voice_rotation_state.json"}
    if merge_newer:
        skip_direct_copy.update({"idea_registry.json", "idea_archive_index.json", "embeddings_store.json", "published_archive.json"})

    for src_jf in sorted(backup_dir.glob("*.json")):
        name = src_jf.name
        dst_jf = current_dir / name
        if name == "published.json" and cur_ok and merge_newer:
            by_id = {str(it["pkg_id"]): dict(it) for it in bak_pub}
            order = [str(it["pkg_id"]) for it in bak_pub]
            for cit in cur_pub:
                pid = str(cit["pkg_id"])
                if pid not in by_id:
                    by_id[pid] = dict(cit)
                    order.append(pid)
                else:
                    m = dict(by_id[pid])
                    for fkey in ("ig_media_id", "fb_post_id", "tg_message_id"):
                        if str(cit.get(fkey) or "").strip() and not str(m.get(fkey) or "").strip():
                            m[fkey] = cit[fkey]
                    for k, v in cit.items():
                        if k in ("ig_media_id", "fb_post_id", "tg_message_id"):
                            continue
                        if k == "published_at":
                            old_t = int(m.get(k) or 0)
                            new_t = int(v or 0)
                            if new_t > 0 and (old_t <= 0 or new_t > old_t):
                                m[k] = new_t
                        elif k in ("ig_published_at", "fb_published_at", "tg_published_at"):
                            old_t = int(m.get(k) or 0)
                            new_t = int(v or 0)
                            if new_t > 0 and (old_t <= 0 or new_t < old_t):
                                m[k] = new_t
                        elif v not in (None, "", []):
                            m[k] = v
                    by_id[pid] = m
            dst_jf.write_text(json.dumps([by_id[k] for k in order], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            merged_files.append(name)
        elif name in skip_direct_copy:
            continue
        else:
            shutil.copyfile(src_jf, dst_jf)
            restored_files.append(name)

    if merge_newer:
        merged_reg, merged_arch = _merge_idea_registry_and_archive(bak_reg, cur_reg, bak_arch, cur_arch)
        if merged_reg or (backup_dir / "idea_registry.json").exists() or (current_dir / "idea_registry.json").exists():
            (current_dir / "idea_registry.json").write_text(json.dumps(merged_reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            merged_files.append("idea_registry.json")
        if merged_arch or (backup_dir / "idea_archive_index.json").exists() or (current_dir / "idea_archive_index.json").exists():
            (current_dir / "idea_archive_index.json").write_text(json.dumps(merged_arch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            merged_files.append("idea_archive_index.json")
        merged_emb = _merge_embeddings_store(bak_emb, cur_emb)
        if merged_emb or (backup_dir / "embeddings_store.json").exists() or (current_dir / "embeddings_store.json").exists():
            (current_dir / "embeddings_store.json").write_text(json.dumps(merged_emb, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
            merged_files.append("embeddings_store.json")
        if cur_pub_arch or bak_pub_arch:
            pa_by_id = {}
            pa_order = []
            for src_pa in (bak_pub_arch if isinstance(bak_pub_arch, list) else [], cur_pub_arch if isinstance(cur_pub_arch, list) else []):
                for it in src_pa:
                    if not isinstance(it, dict):
                        continue
                    k = str(it.get("pkg_id") or "").strip()
                    if not k:
                        continue
                    if k not in pa_by_id:
                        pa_order.append(k)
                        pa_by_id[k] = dict(it)
                    else:
                        m = dict(pa_by_id[k])
                        for fk in ("ig_media_id", "fb_post_id", "tg_message_id"):
                            if it.get(fk) and not m.get(fk):
                                m[fk] = it[fk]
                        old_pa_pub = int(m.get("published_at") or 0)
                        new_pa_pub = int(it.get("published_at") or 0)
                        if new_pa_pub > 0 and (old_pa_pub <= 0 or new_pa_pub > old_pa_pub):
                            m["published_at"] = new_pa_pub
                        for tk in ("ig_published_at", "fb_published_at", "tg_published_at"):
                            old_pt = int(m.get(tk) or 0)
                            new_pt = int(it.get(tk) or 0)
                            if new_pt > 0 and (old_pt <= 0 or new_pt < old_pt):
                                m[tk] = new_pt
                        pa_by_id[k] = m
            (current_dir / "published_archive.json").write_text(json.dumps([pa_by_id[k] for k in pa_order], ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
            merged_files.append("published_archive.json")

    if (backup_dir / "voice_rotation_state.json").exists() or (current_dir / "voice_rotation_state.json").exists():
        (current_dir / "voice_rotation_state.json").write_text(json.dumps(merged_vrot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        merged_files.append("voice_rotation_state.json")
    if merged_pvr or (backup_dir / "pending_voice_reels.json").exists() or (current_dir / "pending_voice_reels.json").exists():
        (current_dir / "pending_voice_reels.json").write_text(json.dumps(merged_pvr, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        merged_files.append("pending_voice_reels.json")
    if merged_rq or (backup_dir / "retry_queue.json").exists() or (current_dir / "retry_queue.json").exists():
        (current_dir / "retry_queue.json").write_text(json.dumps(merged_rq, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        merged_files.append("retry_queue.json")
    if merged_lk or (backup_dir / "publish_inflight.json").exists() or (current_dir / "publish_inflight.json").exists():
        (current_dir / "publish_inflight.json").write_text(json.dumps(merged_lk, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        merged_files.append("publish_inflight.json")

    (current_dir / "published_corrupt.lock").unlink(missing_ok=True)
    # V4.12: الحفاظ الكامل على حالة الإيقاف (paused.flag) ومحتواها عند الاسترجاع — لا تُحذف ولا تُعدّل!
    return {
        "ok": True,
        "status": "restored",
        "restored_files": sorted(set(restored_files)),
        "merged_files": sorted(set(merged_files)),
        "preserved_live_only_files": diff["live_only_preserved_files"],
        "preserved_platform_evidence": lost_evidence if merge_newer else [],
        "backup_count": len(bak_pub),
        "paused_flag_preserved": (current_dir / "paused.flag").exists(),
        "preserved_newer_ids": newer_missing_ids if merge_newer else [],
        "dropped_newer_ids": newer_missing_ids if (allow_downgrade and not merge_newer) else [],
        "diff": diff,
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Safe diff-checked memory restore")
    ap.add_argument("--backup-dir", required=True)
    ap.add_argument("--current-dir", default="memory")
    ap.add_argument("--preview-only", action="store_true")
    ap.add_argument("--merge-newer", action="store_true")
    ap.add_argument("--allow-downgrade", action="store_true")
    args = ap.parse_args()
    if args.preview_only:
        res = preview_restore_diff(Path(args.backup_dir), Path(args.current_dir))
    else:
        res = safe_restore_memory(Path(args.backup_dir), Path(args.current_dir), allow_downgrade=args.allow_downgrade, merge_newer=args.merge_newer)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if not res["ok"]:
        raise SystemExit(1)
