#!/usr/bin/env python3
"""
فحص توافق وترحيل آمن لسجلات الحالة وحزم الطابور القديمة على نسخة مرحلية (V4.10):
  1. سجلات `memory/published.json`:
       - يرحّل الصيغ القديمة المعروفة (`id -> pkg_id`, تواريخ ISO، محاور قديمة، `idea_embedding`) على نسخة مرحلية.
       - ممنوع تخمين تاريخ ناقص، ويحترم قفل التلف `published_corrupt.lock` دون تجاوزه.
  2. حزم الطابور القديمة `queue/pkg_*.json` التي لا تحتوي `required_platforms`:
       - يعرضها كلها صراحةً في المعاينة (`queue_packages_preview`).
       - يحدد `required_platforms` **فقط** من دليل محفوظ موثّق (`audit_log.json`، `published.json`، أو وجود معرّفي IG+FB معاً، أو `text_post` مكتمل على FB).
       - يترك أي حزمة ملتبسة للمراجعة (`ambiguous_left_for_review`): **لا يحذف أي حزمة ولا يفترض أنها مكتملة بغير دليل!**
"""
import argparse
import datetime
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.config import EMBEDDING_DIM, GEMINI_EMBEDDING_MODEL, LEGACY_PILLAR_MAP
from core.memory import normalize_embedding, normalize_embeddings_store, validate_published_record


def _parse_deterministic_timestamp(rec: dict) -> tuple[bool, int | None, str]:
    if "published_at" in rec:
        val = rec["published_at"]
        if isinstance(val, bool) or val is None:
            return False, None, f"published_at غير صالح ({val!r})"
        if isinstance(val, (int, float)):
            return True, int(val), "numeric"
        if isinstance(val, str) and val.strip():
            s = val.strip()
            if s.isdigit():
                return True, int(s), "numeric_str"
            try:
                iso = s.replace("Z", "+00:00")
                dt = datetime.datetime.fromisoformat(iso)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                return True, int(dt.timestamp()), "iso_published_at"
            except Exception:
                return False, None, f"تاريخ غير قابل للقراءة في published_at ({s!r})"
        return False, None, f"published_at غير صالح ({val!r})"

    for alt_k in ("timestamp", "ts"):
        if alt_k in rec and rec[alt_k] is not None and not isinstance(rec[alt_k], bool):
            val = rec[alt_k]
            if isinstance(val, (int, float)):
                return True, int(val), f"migrated_from_{alt_k}"
            if isinstance(val, str) and val.strip().isdigit():
                return True, int(val.strip()), f"migrated_from_{alt_k}"

    for dt_k in ("date_cairo", "date"):
        raw_d = str(rec.get(dt_k) or "").strip()
        if raw_d:
            try:
                iso = raw_d.replace("Z", "+00:00")
                if len(iso) == 10:
                    d_obj = datetime.date.fromisoformat(iso)
                    dt = datetime.datetime(d_obj.year, d_obj.month, d_obj.day, tzinfo=datetime.timezone.utc)
                else:
                    dt = datetime.datetime.fromisoformat(iso)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=datetime.timezone.utc)
                return True, int(dt.timestamp()), f"migrated_from_{dt_k}"
            except Exception:
                return False, None, f"تاريخ غير قابل للقراءة في {dt_k} ({raw_d!r})"

    return False, None, "تاريخ النشر ناقص بالكامل (ممنوع تخمين تاريخ غير موجود)"


def _infer_legacy_package_platforms(
    pkg: dict,
    *,
    audit_by_pkg: dict[str, list[dict]],
    pub_by_pkg: dict[str, dict],
) -> tuple[list[str] | None, str]:
    """
    يستنتج `required_platforms` لحزمة قديمة من دليل محفوظ فقط — ولا يفترض الاكتمال بغير دليل:
      - يعيد (platforms_list, evidence_source) إن وُجد دليل قاطع.
      - يعيد (None, reason) إذا كانت الحزمة ملتبسة وتجب إبقائها للمراجعة!
    """
    pid = str(pkg.get("pkg_id") or "").strip()
    fmt = str(pkg.get("format") or "").strip().lower()
    pub_state = str(pkg.get("published_state") or "").strip().lower()
    ig_id = str(pkg.get("ig_media_id") or "").strip()
    fb_id = str(pkg.get("fb_post_id") or "").strip()
    sel = str(pkg.get("selected_target") or "").strip().lower()

    # 1) دليل صريح داخل الحزمة: selected_target
    if sel == "ig":
        return (["ig", "fb"] if fb_id else ["ig"]), "pkg:selected_target=ig"
    if sel == "fb":
        return (["ig", "fb"] if ig_id else ["fb"]), "pkg:selected_target=fb"
    if sel == "both":
        return (["fb"] if fmt == "text_post" else ["ig", "fb"]), "pkg:selected_target=both"

    # 2) دليل محفوظ في audit_log.json (سجل نشر ناجح يوثّق target الذي اختاره المستخدم!)
    for aud in reversed(audit_by_pkg.get(pid, [])):
        if aud.get("action") == "publish" and aud.get("status") in ("success", "skipped_idempotent"):
            tgt = str(aud.get("target") or "").strip().lower()
            if tgt == "ig":
                return ["ig"], "audit_log:publish_success:target=ig"
            if tgt == "fb":
                return ["fb"], "audit_log:publish_success:target=fb"
            if tgt == "both":
                return (["fb"] if fmt == "text_post" else ["ig", "fb"]), "audit_log:publish_success:target=both"

    # 3) دليل قاطع: text_post لا يُنشر إلا على فيسبوك
    if fmt == "text_post" and (fb_id or pub_state == "fb" or (pid in pub_by_pkg and pub_by_pkg[pid].get("fb_post_id"))):
        return ["fb"], "pkg:format=text_post+fb_evidence"

    # 4) دليل قاطع: اكتمال المنصتين معاً (IG + FB IDs موجودة في الحزمة أو في published.json)
    pub_rec = pub_by_pkg.get(pid) or {}
    has_ig = bool(ig_id or pub_rec.get("ig_media_id"))
    has_fb = bool(fb_id or pub_rec.get("fb_post_id"))
    if has_ig and has_fb:
        return ["ig", "fb"], "saved_evidence:both_ig_and_fb_ids"

    # 5) غير ذلك (مثلاً: published_state="ig" أو "" بدون دليل محفوظ على أن المستخدم اختار IG فقط) -> ملتبسة وتُترك للمراجعة!
    return None, (
        f"لا يوجد دليل محفوظ يحدد المنصات المطلوبة للحزمة #{pid} "
        f"(format={fmt or '?'}, published_state={pub_state or 'empty'}) — تُترك للمراجعة دون حذف أو افتراض اكتمال."
    )


def migrate_memory_on_copy(memory_dir: Path, *, queue_dir: Path | None = None, apply: bool = False) -> dict:
    if not memory_dir.exists():
        return {"ok": False, "status": "missing_dir", "reason": f"المجلد غير موجود: {memory_dir}"}
    if (memory_dir / "published_corrupt.lock").exists():
        return {
            "ok": False,
            "status": "corrupt_lock_active",
            "reason": "قفل التلف (published_corrupt.lock) نشط — أوقف الترحيل وحافظ على الملف الأصلي للمراجعة أو الاسترجاع.",
        }

    with tempfile.TemporaryDirectory(prefix="hekayax_mig_stage_") as td:
        stage_dir = Path(td) / "memory"
        shutil.copytree(memory_dir, stage_dir)

        stage_queue_dir: Path | None = None
        if queue_dir is not None and queue_dir.exists():
            stage_queue_dir = Path(td) / "queue"
            shutil.copytree(queue_dir, stage_queue_dir)

        pub_p = stage_dir / "published.json"
        emb_p = stage_dir / "embeddings_store.json"
        aud_p = stage_dir / "audit_log.json"
        migrated_records = 0
        extracted_embeddings = 0
        changes: list[str] = []
        errors: list[str] = []
        final_pub_list: list[dict] = []

        if pub_p.exists():
            try:
                raw_pub = json.loads(pub_p.read_text(encoding="utf-8"))
            except Exception as exc:
                return {"ok": False, "status": "corrupt_json", "reason": f"ملف published.json تالف (JSON غير صالح): {exc} — لم يُمس الأصل.", "original_untouched": True}
            if not isinstance(raw_pub, list):
                return {"ok": False, "status": "invalid_schema", "reason": f"جذر published.json ليس قائمة ({type(raw_pub).__name__}) — لم يُمس الأصل.", "original_untouched": True}

            emb_store = {}
            if emb_p.exists():
                try:
                    loaded_emb = json.loads(emb_p.read_text(encoding="utf-8"))
                    if isinstance(loaded_emb, dict):
                        emb_store = loaded_emb
                except Exception as exc:
                    return {"ok": False, "status": "corrupt_embeddings", "reason": f"embeddings_store.json تالف: {exc} — لم يُمس الأصل.", "original_untouched": True}

            new_pub: list[dict] = []
            for idx, item in enumerate(raw_pub):
                if not isinstance(item, dict):
                    errors.append(f"السجل {idx}: ليس كائناً (dict) بل {type(item).__name__}")
                    continue
                rec = dict(item)
                rec_changed = False

                if not rec.get("pkg_id") and rec.get("id"):
                    rec["pkg_id"] = str(rec.pop("id")).strip()
                    rec_changed = True
                    changes.append(f"record[{idx}]: id -> pkg_id ({rec['pkg_id']})")

                ok_ts, parsed_ts, ts_note = _parse_deterministic_timestamp(rec)
                if not ok_ts or parsed_ts is None:
                    errors.append(f"السجل {idx} ({rec.get('pkg_id', '?')}): {ts_note}")
                    continue
                if rec.get("published_at") != parsed_ts:
                    rec["published_at"] = parsed_ts
                    rec_changed = True
                    changes.append(f"record[{idx}]: published_at ({ts_note})")

                old_pil = str(rec.get("pillar") or "").strip().lower()
                if old_pil in LEGACY_PILLAR_MAP:
                    rec["pillar"] = LEGACY_PILLAR_MAP[old_pil]
                    rec_changed = True
                    changes.append(f"record[{idx}]: pillar {old_pil} -> {rec['pillar']}")

                emb_vec = rec.pop("idea_embedding", None)
                emb_model = rec.pop("embedding_model", "")
                emb_dim = rec.pop("embedding_dim", 0)
                if isinstance(emb_vec, list) and emb_vec and rec.get("pkg_id"):
                    nv = normalize_embedding(emb_vec)
                    if nv:
                        emb_store[str(rec["pkg_id"])] = {
                            "vector": nv,
                            "model": emb_model or GEMINI_EMBEDDING_MODEL,
                            "dim": int(emb_dim or len(nv) or EMBEDDING_DIM),
                            "title": str(rec.get("title") or "")[:120],
                            "format": str(rec.get("format") or ""),
                            "ts": parsed_ts,
                        }
                        extracted_embeddings += 1
                        rec_changed = True

                ok_v, err_v = validate_published_record(rec, idx)
                if not ok_v:
                    errors.append(f"السجل {idx}: فشل التحقق بعد الترحيل ({err_v})")
                    continue
                if rec_changed:
                    migrated_records += 1
                new_pub.append(rec)

            if errors:
                return {"ok": False, "status": "migration_blocked_invalid_or_missing_fields", "errors": errors, "reason": "توقّف الترحيل على النسخة المرحلية دون لمس الأصل: " + " | ".join(errors[:4]), "original_untouched": True}

            final_pub_list = new_pub
            pub_p.write_text(json.dumps(new_pub, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if extracted_embeddings > 0:
                # V4.63 (بند ٣): الترحيل بيكتب مخزن الإصدار 2 (فضاءات provider:model:dim) مش الصيغة المسطّحة.
                emb_p.write_text(
                    json.dumps(normalize_embeddings_store(emb_store), ensure_ascii=False, separators=(",", ":")) + "\n",
                    encoding="utf-8",
                )

        # فحص ومعاينة حزم الطابور القديمة التي تفتقر لـ required_platforms (V4.10)!
        audit_by_pkg: dict[str, list[dict]] = {}
        if aud_p.exists():
            try:
                aud_items = json.loads(aud_p.read_text(encoding="utf-8"))
                if isinstance(aud_items, list):
                    for a in aud_items:
                        if isinstance(a, dict) and a.get("pkg_id"):
                            audit_by_pkg.setdefault(str(a["pkg_id"]), []).append(a)
            except Exception:
                pass
        pub_by_pkg = {str(it.get("pkg_id") or ""): it for it in final_pub_list if it.get("pkg_id")}

        queue_packages_preview: list[dict] = []
        queue_pkgs_inferred: list[Path] = []
        queue_pkgs_ambiguous: list[str] = []

        if stage_queue_dir is not None:
            for qp in sorted(stage_queue_dir.glob("pkg_*.json")):
                try:
                    pkg_obj = json.loads(qp.read_text(encoding="utf-8"))
                except Exception as exc:
                    queue_packages_preview.append({
                        "file": qp.name,
                        "pkg_id": qp.stem.replace("pkg_", "", 1),
                        "resolution": "corrupt_left_untouched",
                        "reason": f"JSON تالف في الحزمة: {exc}",
                    })
                    continue
                if not isinstance(pkg_obj, dict):
                    continue
                if isinstance(pkg_obj.get("required_platforms"), list) and pkg_obj["required_platforms"]:
                    continue  # حزمة حديثة تحتوي required_platforms بالفعل

                pid = str(pkg_obj.get("pkg_id") or qp.stem.replace("pkg_", "", 1))
                inferred_plats, ev_src_or_reason = _infer_legacy_package_platforms(
                    pkg_obj, audit_by_pkg=audit_by_pkg, pub_by_pkg=pub_by_pkg,
                )
                if inferred_plats is not None:
                    pkg_obj["required_platforms"] = inferred_plats
                    pkg_obj["required_platforms_inferred_from"] = ev_src_or_reason
                    qp.write_text(json.dumps(pkg_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    queue_pkgs_inferred.append(qp)
                    changes.append(f"queue/{qp.name}: required_platforms={inferred_plats} ({ev_src_or_reason})")
                    queue_packages_preview.append({
                        "file": qp.name,
                        "pkg_id": pid,
                        "format": pkg_obj.get("format", ""),
                        "published_state": pkg_obj.get("published_state", ""),
                        "resolution": "inferred_from_evidence",
                        "inferred_required_platforms": inferred_plats,
                        "evidence_source": ev_src_or_reason,
                    })
                else:
                    # حزمة ملتبسة: تُعرض في المعاينة وتُترك للمراجعة اليدوية دون حذف أو افتراض اكتمال!
                    queue_pkgs_ambiguous.append(pid)
                    queue_packages_preview.append({
                        "file": qp.name,
                        "pkg_id": pid,
                        "format": pkg_obj.get("format", ""),
                        "published_state": pkg_obj.get("published_state", ""),
                        "resolution": "ambiguous_left_for_review",
                        "inferred_required_platforms": None,
                        "reason": ev_src_or_reason,
                    })

        backup_files: list[str] = []
        any_work = bool(migrated_records > 0 or extracted_embeddings > 0 or queue_pkgs_inferred)
        if apply and any_work:
            ts_tag = int(time.time())
            if migrated_records > 0 or extracted_embeddings > 0:
                for fname in ("published.json", "embeddings_store.json"):
                    orig_f = memory_dir / fname
                    staged_f = stage_dir / fname
                    if staged_f.exists():
                        if orig_f.exists():
                            bak_f = memory_dir / f"{fname}.pre_migration.{ts_tag}.bak"
                            shutil.copyfile(orig_f, bak_f)
                            backup_files.append(bak_f.name)
                        shutil.copyfile(staged_f, orig_f)
            if queue_dir is not None and queue_pkgs_inferred:
                for staged_qp in queue_pkgs_inferred:
                    orig_qp = queue_dir / staged_qp.name
                    if orig_qp.exists():
                        bak_qp = queue_dir / f"{staged_qp.name}.pre_migration.{ts_tag}.bak"
                        shutil.copyfile(orig_qp, bak_qp)
                        backup_files.append(f"queue/{bak_qp.name}")
                    shutil.copyfile(staged_qp, orig_qp)

        return {
            "ok": True,
            "status": "migrated" if (apply and any_work) else "compatible_staged_ok",
            "applied": bool(apply and any_work),
            "migrated_records": migrated_records,
            "extracted_embeddings": extracted_embeddings,
            "queue_packages_preview": queue_packages_preview,
            "queue_packages_inferred_count": len(queue_pkgs_inferred),
            "queue_packages_ambiguous_ids": queue_pkgs_ambiguous,
            "changes": changes,
            "backup_files": backup_files,
            "original_untouched": not bool(apply and any_work),
        }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Safe staged state & legacy queue compatibility check & migration")
    ap.add_argument("--memory-dir", default="memory")
    ap.add_argument("--queue-dir", default="queue")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    q_arg = Path(args.queue_dir) if args.queue_dir else None
    res = migrate_memory_on_copy(Path(args.memory_dir), queue_dir=q_arg, apply=args.apply)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if not res["ok"]:
        raise SystemExit(1)
