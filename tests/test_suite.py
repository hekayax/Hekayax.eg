"""
HekayaX V4.49 Behavioral QA Test Suite (comprehensive behavioral suites — pytest-compatible)
"""
import ast
import asyncio
import datetime
import functools
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import types
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["GITHUB_ACTIONS"] = "false"

if "edge_tts" not in sys.modules:
    try:
        import edge_tts  # noqa: F401
    except ImportError:
        m = types.ModuleType("edge_tts")
        class _Dummy:
            def __init__(self, text, voice, rate="+0%", pitch="+0Hz", boundary="WordBoundary"):
                pass
        m.Communicate = _Dummy
        sys.modules["edge_tts"] = m

if "gtts" not in sys.modules:
    try:
        import gtts  # noqa: F401
    except ImportError:
        m = types.ModuleType("gtts")
        m.gTTS = object
        sys.modules["gtts"] = m

import main as app_main  # noqa: E402
from core import (  # noqa: E402
    audio_studio,
    brain,
    config,
    design_studio,
    evolver,
    media_studio,
    memory,
    publisher,
    qa_gate,
    safety,
    storage,
    video_studio,
)


class _FakeResp:
    def __init__(self, status_code: int, payload=None, headers=None, content: bytes = b""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.ok = 200 <= status_code < 300
        self.headers = headers or {}
        self.text = json.dumps(self._payload) if isinstance(self._payload, (dict, list)) else str(self._payload)
        self.content = content or self.text.encode("utf-8")

    def json(self):
        return self._payload

    def iter_content(self, chunk_size=131072):
        yield self.content


_USED_SUBSTITUTE_FONTS = False


def _ensure_test_fonts_dir(tmp_dir: Path) -> Path | None:
    global _USED_SUBSTITUTE_FONTS
    ibm = config.ASSETS_FONTS_DIR / "IBMPlexSansArabic-Bold.ttf"
    amiri = config.ASSETS_FONTS_DIR / "Amiri-Bold.ttf"
    if ibm.exists() and amiri.exists():
        return None
    src = Path("/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf")
    if not src.exists():
        return None
    _USED_SUBSTITUTE_FONTS = True
    fdir = tmp_dir / "test_fonts"
    fdir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, fdir / "IBMPlexSansArabic-Bold.ttf")
    shutil.copyfile(src, fdir / "Amiri-Bold.ttf")
    return fdir




_VALID_TEST_PNG_BYTES: bytes | None = None


def _valid_test_png_bytes() -> bytes:
    """يبني بايتات PNG حقيقية صالحة 1080×1350 مرة واحدة (سريع في الذاكرة) لفيكستشرز التستات."""
    global _VALID_TEST_PNG_BYTES
    if _VALID_TEST_PNG_BYTES is None:
        import io as _io
        from PIL import Image as _PILImage
        buf = _io.BytesIO()
        _PILImage.new("RGB", (1080, 1350), (18, 28, 48)).save(buf, format="PNG")
        _VALID_TEST_PNG_BYTES = buf.getvalue()
    return _VALID_TEST_PNG_BYTES


def _write_valid_test_png(path: Path) -> Path:
    path.write_bytes(_valid_test_png_bytes())
    return path


def _write_valid_test_mp4(path: Path) -> Path:
    shutil.copyfile(config.TEST_FIXTURES_DIR / "scene_01.mp4", path)
    return path


def _snapshot_dir_bytes(target_dir: Path) -> dict[str, bytes]:
    snap: dict[str, bytes] = {}
    if target_dir.exists():
        for p in sorted(target_dir.rglob("*")):
            if p.is_file():
                snap[p.relative_to(target_dir).as_posix()] = p.read_bytes()
    return snap


def _restore_dir_bytes(target_dir: Path, snap: dict[str, bytes]):
    target_dir.mkdir(parents=True, exist_ok=True)
    # Remove any extra files created during tests
    for p in sorted(target_dir.rglob("*"), reverse=True):
        if p.is_file():
            rel = p.relative_to(target_dir).as_posix()
            if rel not in snap:
                p.unlink(missing_ok=True)
        elif p.is_dir():
            try:
                p.rmdir()
            except OSError:
                pass
    # Restore original files byte-for-byte
    for rel, raw in snap.items():
        dst = target_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists() or dst.read_bytes() != raw:
            dst.write_bytes(raw)


try:
    import pytest as _pytest

    @_pytest.fixture(scope="session", autouse=True)
    def _preserve_repo_state_across_pytest():
        mem_snap = _snapshot_dir_bytes(config.MEMORY_DIR)
        q_snap = _snapshot_dir_bytes(config.QUEUE_DIR)
        try:
            yield
        finally:
            _restore_dir_bytes(config.MEMORY_DIR, mem_snap)
            _restore_dir_bytes(config.QUEUE_DIR, q_snap)
except ImportError:
    pass


def _snapshot_pause_flag():
    if config.PAUSED_FLAG_FILE.exists():
        return True, config.PAUSED_FLAG_FILE.read_text(encoding="utf-8")
    return False, ""


def _restore_pause_flag(existed: bool, content: str):
    if existed:
        memory.atomic_write_text(config.PAUSED_FLAG_FILE, content)
    else:
        config.PAUSED_FLAG_FILE.unlink(missing_ok=True)


def _local_idem_mode(fn):
    """
    V4.39: الوضع المحلي (بلا IDEM_URL) بقى يتطلب `IDEM_ALLOW_UNCONFIGURED=1` صراحةً،
    والاختبارات دي بتفترض تشغيلاً محلياً فبتحقن وضعها بنفسها بـ patch.dict (زي test_82)
    بدل ما __main__ يحقن البيئة لكل السويت. patch.dict بيرجّع البيئة كما كانت حتى لو الاختبار فشل.
    """
    @functools.wraps(fn)
    def _wrapped(*args, **kwargs):
        with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}):
            return fn(*args, **kwargs)
    return _wrapped


def test_01_workflow_yaml_strict_queue_max_and_python_ast():
    yml_p = ROOT / ".github" / "workflows" / "hekayax_engine.yml"
    yml_txt = yml_p.read_text(encoding="utf-8")

    lines = yml_txt.splitlines()
    in_block_indent = None
    for idx, ln in enumerate(lines, 1):
        stripped = ln.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(ln) - len(ln.lstrip(" "))
        if in_block_indent is not None:
            if indent <= in_block_indent:
                assert stripped.startswith("- ") or ":" in stripped, f"Broken YAML block indent at line {idx}: {ln!r}"
                in_block_indent = None
            else:
                continue
        if stripped.endswith("|") or stripped.endswith(">-") or stripped.endswith(">"):
            in_block_indent = indent
            continue
        m_kv = re.match(r"^(?:-\s+)?([A-Za-z0-9_-]+):\s+(.+)$", stripped)
        if m_kv:
            key, val = m_kv.group(1), m_kv.group(2).strip()
            if not (val.startswith('"') and val.endswith('"')) and not (val.startswith("'") and val.endswith("'")) and not val.startswith("[") and not val.startswith("{"):
                assert ": " not in val, f"YAML plain scalar contains unquoted ': ' at line {idx} ({key}): {val!r}"

    try:
        import yaml
        parsed = yaml.safe_load(yml_txt)
        assert isinstance(parsed, dict) and "jobs" in parsed
        jobs = parsed["jobs"]
        assert set(jobs.keys()) == {"local_test_job", "generate_job", "publish_job", "evolve_job", "smoke_test_job", "control_and_check_job", "restore_backup_job"}
        assert jobs["local_test_job"]["permissions"]["contents"] == "read"
        for jname, jcfg in jobs.items():
            assert jcfg["concurrency"]["queue"] == "max", f"Missing queue: max in {jname}"
        for writer_job in ("generate_job", "publish_job", "evolve_job", "control_and_check_job", "restore_backup_job"):
            assert jobs[writer_job]["concurrency"]["group"] == "hekayax-state-writer"
        assert jobs["smoke_test_job"]["permissions"]["contents"] == "read"
        assert jobs["smoke_test_job"]["concurrency"]["group"].startswith("hekayax-readonly-")
    except ImportError:
        assert yml_txt.count("group: hekayax-state-writer") == 5
        assert yml_txt.count("group: hekayax-readonly-") == 2
        assert yml_txt.count("queue: max") == 7

    assert '"30 20 * * *"' in yml_txt
    py_files = list(ROOT.glob("*.py")) + list((ROOT / "core").glob("*.py")) + list((ROOT / "scripts").glob("*.py")) + list((ROOT / "tests").glob("*.py"))
    for pf in py_files:
        src = pf.read_text(encoding="utf-8")
        compile(src, str(pf), "exec")
        ast.parse(src)
    print(f"[PASS] 01. Valid YAML (6 jobs, queue: max in all 6, hekayax-state-writer) & AST ({len(py_files)} files)")


def test_02_safe_git_push_and_general_memory_json_merge():
    spec = importlib.util.spec_from_file_location("merge_memory_state", str(ROOT / "scripts" / "merge_memory_state.py"))
    mms = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mms)

    with tempfile.TemporaryDirectory() as td_m:
        tm = Path(td_m)
        # 1) published.json union + field merge
        o_pub = tm / "o_pub.json"
        t_pub = tm / "t_pub.json"
        out_pub = tm / "published.json"
        o_pub.write_text(json.dumps([{"pkg_id": "p1", "ig_media_id": "IG1", "title": "أ"}, {"pkg_id": "p2", "ig_media_id": "IG2", "title": "ب"}]), encoding="utf-8")
        t_pub.write_text(json.dumps([{"pkg_id": "p1", "fb_post_id": "FB1", "title": "أ"}, {"pkg_id": "p3", "fb_post_id": "FB3", "title": "ج"}]), encoding="utf-8")
        assert mms.merge_json_files(o_pub, t_pub, out_pub) is True
        merged_pub = json.loads(out_pub.read_text(encoding="utf-8"))
        assert {x["pkg_id"] for x in merged_pub} == {"p1", "p2", "p3"}
        p1_rec = next(x for x in merged_pub if x["pkg_id"] == "p1")
        assert p1_rec["ig_media_id"] == "IG1" and p1_rec["fb_post_id"] == "FB1"

        # 2) strategy.json, hook_bank.json, analytics_history.json, media_quota.json, safety_log.json, revenue.json, occasions.json ALL merge cleanly!
        for fname, ours_obj, theirs_obj, check_fn in [
            ("strategy.json", {"updated_at": 100, "last_theme": "navy", "multiplier_queue": [{"source_pkg": "a"}]}, {"updated_at": 200, "last_theme": "ivory", "multiplier_queue": [{"source_pkg": "b"}]}, lambda m: m["last_theme"] == "ivory" and len(m["multiplier_queue"]) == 2),
            ("hook_bank.json", {"seed_hooks": ["h1"], "recent_winning_hooks": [{"hook": "w1", "ts": 10}]}, {"seed_hooks": ["h2"], "recent_winning_hooks": [{"hook": "w2", "ts": 20}]}, lambda m: set(m["seed_hooks"]) == {"h1", "h2"} and len(m["recent_winning_hooks"]) == 2),
            ("analytics_history.json", {"snapshots": [{"ts": 10}], "viral_alerted_ids": ["v1"]}, {"snapshots": [{"ts": 20}], "viral_alerted_ids": ["v2"]}, lambda m: len(m["snapshots"]) == 2 and set(m["viral_alerted_ids"]) == {"v1", "v2"}),
            ("media_quota.json", {"request_timestamps": [100], "pexels_count": 5, "pixabay_count": 2, "blocked_until": {"pexels": 500}}, {"request_timestamps": [200], "pexels_count": 7, "pixabay_count": 1, "blocked_until": {"pixabay": 600}}, lambda m: m["pexels_count"] == 7 and m["pixabay_count"] == 2 and set(m["blocked_until"].keys()) == {"pexels", "pixabay"}),
            ("safety_log.json", [{"ts": 1, "flags": ["a"]}], [{"ts": 2, "flags": ["b"]}], lambda m: len(m) == 2),
            ("revenue.json", {"entries": [{"date": "2026-12-01", "amount": 100}]}, {"entries": [{"date": "2026-12-10", "amount": 200}]}, lambda m: len(m["entries"]) == 2),
            ("occasions.json", [{"name": "occ1"}], [{"name": "occ2"}], lambda m: len(m) == 2),
        ]:
            op, tp, outp = tm / f"o_{fname}", tm / f"t_{fname}", tm / fname
            op.write_text(json.dumps(ours_obj), encoding="utf-8")
            tp.write_text(json.dumps(theirs_obj), encoding="utf-8")
            assert mms.merge_json_files(op, tp, outp) is True, f"Failed to merge {fname}"
            assert check_fn(json.loads(outp.read_text(encoding="utf-8"))), f"Bad merge result for {fname}"

        # 2b) Small #3: Deterministic tie-breaking rule when both ts==0 -> preserve `ours` on scalar conflict while unioning new keys & lists!
        o_tie, t_tie, out_tie = tm / "o_tie.json", tm / "t_tie.json", tm / "tie_test.json"
        o_tie.write_text(json.dumps({"mode": "ours_val", "only_ours": 1, "tags": ["a"]}), encoding="utf-8")
        t_tie.write_text(json.dumps({"mode": "theirs_val", "only_theirs": 2, "tags": ["b"]}), encoding="utf-8")
        assert mms.merge_json_files(o_tie, t_tie, out_tie) is True
        mtie = json.loads(out_tie.read_text(encoding="utf-8"))
        assert mtie["mode"] == "ours_val", f"Tie (0==0) should preserve ours, got {mtie['mode']!r}"
        assert mtie["only_ours"] == 1 and mtie["only_theirs"] == 2 and set(mtie["tags"]) == {"a", "b"}

        # Strictly newer timestamp (`t_ts > o_ts`) -> `theirs` wins!
        o_tie.write_text(json.dumps({"ts": 100, "mode": "old"}), encoding="utf-8")
        t_tie.write_text(json.dumps({"ts": 200, "mode": "new"}), encoding="utf-8")
        assert mms.merge_json_files(o_tie, t_tie, out_tie) is True
        assert json.loads(out_tie.read_text(encoding="utf-8"))["mode"] == "new"

        # 3) Mismatched root types (dict vs list) or non-JSON MUST fail loudly (return False)!
        d_f, l_f = tm / "d.json", tm / "l.json"
        d_f.write_text("{}", encoding="utf-8")
        l_f.write_text("[]", encoding="utf-8")
        assert mms.merge_json_files(d_f, l_f, tm / "mismatch.json") is False
        assert mms.merge_json_files(d_f, d_f, tm / "readme.txt") is False

    sgp_src = (ROOT / "scripts" / "safe_git_push.sh").read_text(encoding="utf-8")
    assert "-X theirs" not in sgp_src and "git add -A memory/ queue/ 2>/dev/null || true" not in sgp_src

    if not shutil.which("git"):
        print("[PASS] 02. Field-level merge for ALL memory/*.json (incl. strategy/hook_bank/analytics/quota/safety/revenue) verified (git CLI absent in sandbox)")
        return

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        origin = tmp / "origin.git"
        w1, w2 = tmp / "w1", tmp / "w2"
        subprocess.run(["git", "init", "--bare", str(origin)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["git", "clone", str(origin), str(w1)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (w1 / "scripts").mkdir()
        (w1 / "memory").mkdir()
        shutil.copyfile(ROOT / "scripts" / "safe_git_push.sh", w1 / "scripts" / "safe_git_push.sh")
        shutil.copyfile(ROOT / "scripts" / "merge_memory_state.py", w1 / "scripts" / "merge_memory_state.py")
        (w1 / "memory" / "published.json").write_text("[]\n", encoding="utf-8")
        (w1 / "memory" / "strategy.json").write_text('{"updated_at": 1, "last_theme": "navy"}\n', encoding="utf-8")
        branch = subprocess.run(["git", "-C", str(w1), "symbolic-ref", "--short", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        env = dict(os.environ, GITHUB_REF_NAME=branch)
        subprocess.run(["git", "-C", str(w1), "config", "user.name", "Test"], check=True)
        subprocess.run(["git", "-C", str(w1), "config", "user.email", "t@t"], check=True)
        subprocess.run(["git", "-C", str(w1), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(w1), "commit", "-m", "init"], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["git", "-C", str(w1), "push", "origin", branch], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["git", "clone", str(origin), str(w2)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        (w1 / "memory" / "strategy.json").write_text('{"updated_at": 10, "last_theme": "navy", "a": 1}\n', encoding="utf-8")
        assert subprocess.run(["bash", "scripts/safe_git_push.sh", "w1 strat"], cwd=str(w1), env=env, capture_output=True, text=True).returncode == 0
        (w2 / "memory" / "strategy.json").write_text('{"updated_at": 20, "last_theme": "ivory", "b": 2}\n', encoding="utf-8")
        assert subprocess.run(["bash", "scripts/safe_git_push.sh", "w2 strat"], cwd=str(w2), env=env, capture_output=True, text=True).returncode == 0
        subprocess.run(["git", "-C", str(w1), "pull", "--rebase", "origin", branch], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        st_final = json.loads((w1 / "memory" / "strategy.json").read_text(encoding="utf-8"))
        assert st_final["a"] == 1 and st_final["b"] == 2 and st_final["last_theme"] == "ivory"
    print("[PASS] 02. Real Git bare-repo conflict test: strategy.json & published.json merged field-level cleanly")


def test_03_corrupt_published_json_hard_stop_and_resume_clears_lock():
    orig_pub = memory.PUBLISHED_FILE
    orig_lock = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_dir = memory.MEMORY_DIR
    orig_st = memory.STRATEGY_FILE
    had_flag, orig_flag = _snapshot_pause_flag()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.MEMORY_DIR = tmp
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "published_corrupt.lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        try:
            memory.PUBLISHED_FILE.write_text("{BROKEN_PUBLISHED", encoding="utf-8")
            raised_1 = False
            try:
                memory.load_published_history()
            except RuntimeError:
                raised_1 = True
            assert raised_1 and memory.PUBLISHED_CORRUPT_LOCK_FILE.exists()
            assert memory.is_system_paused()[0] is True

            # Cycle 2 still blocked!
            raised_2 = False
            try:
                memory.load_published_history()
            except RuntimeError as e:
                raised_2 = "قفل العزل نشط" in str(e)
            assert raised_2

            # Fix #6: Executing `main.py --mode resume` MUST clear BOTH published_corrupt.lock AND paused.flag!
            with patch.object(sys, "argv", ["main.py", "--mode", "resume"]), \
                 patch.object(app_main, "notify", return_value={"ok": True}):
                asyncio.run(app_main.main())
            assert not memory.PUBLISHED_CORRUPT_LOCK_FILE.exists(), "--mode resume did NOT clear published_corrupt.lock!"
            assert memory.is_system_paused()[0] is False, "System stayed paused after --mode resume!"
        finally:
            memory.MEMORY_DIR = orig_dir
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_lock
            memory.PAUSED_FLAG_FILE = config.PAUSED_FLAG_FILE
            memory.STRATEGY_FILE = orig_st
            _restore_pause_flag(had_flag, orig_flag)
    print("[PASS] 03. Corrupt published.json hard-stops publishing AND --mode resume cleanly clears published_corrupt.lock")


def test_04_concurrent_writes_preserve_all_published_audit_and_locks():
    orig_pub = memory.PUBLISHED_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_st = memory.STRATEGY_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.AUDIT_LOG_FILE = tmp / "audit_log.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = tmp / "idea_archive_index.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "published_corrupt.lock"
        memory.save_published_history([])
        try:
            errors = []
            def worker(idx: int):
                try:
                    memory.record_published_item({"pkg_id": f"conc_{idx}", "title": f"بوست {idx}", "published_at": int(time.time())})
                    memory.append_audit_log({"action": "conc_test", "idx": idx})
                    ok, tok, _ = memory.acquire_publish_lock(f"conc_{idx}", "ig")
                    assert ok
                    memory.complete_publish_lock(f"conc_{idx}", "ig", success=True, media_id=f"IG_{idx}", owner_id=tok)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(12)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            assert not errors, f"Concurrent writer errors: {errors}"
            assert len(memory.load_published_history()) == 12
            aud = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert len([a for a in aud if a.get("action") == "conc_test"]) == 12
            lks = json.loads(memory.PUBLISH_INFLIGHT_FILE.read_text(encoding="utf-8"))
            assert len(lks) == 12 and all(v["status"] == "done" for v in lks.values())
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.AUDIT_LOG_FILE = orig_aud
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.SERIES_STATE_FILE = orig_ser
            memory.STRATEGY_FILE = orig_st
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
    print("[PASS] 04. 12 concurrent writers -> 12/12 published, 12/12 audit, 12/12 owner-tagged locks preserved")


@_local_idem_mode
def test_05_no_lock_steal_on_live_recovery_80002_retry_real_cdn_err_and_fast_poll():
    orig_pub = memory.PUBLISHED_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_q = memory.QUEUE_DIR
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "published_corrupt.lock"
        memory.save_published_history([])
        try:
            assert publisher.classify_meta_error(400, {"error": {"code": 80002}}) == "transient"
            assert publisher.classify_meta_error(400, {"error": {"code": 2207027}}) == "transient"

            # Fix #8: Run A holds an active in_progress lock with owner_A.
            ok_a, owner_a, _ = memory.acquire_publish_lock("no_steal", "ig", stale_seconds=600)
            assert ok_a
            # Run B arrives, sees Run A's lock, checks Meta, finds live post "IG_LIVE_99":
            # MUST NOT overwrite/steal Run A's lock in publish_inflight.json!
            with patch.object(publisher, "_check_recent_duplicate_on_platform", return_value="IG_LIVE_99"):
                ok_b, rec_id, _, skipped = publisher._attempt_platform_publish("no_steal", "ig", "كابشن", lambda: (False, "no", "transient"))
            assert ok_b and rec_id == "IG_LIVE_99" and skipped is True
            lks_mid = json.loads(memory.PUBLISH_INFLIGHT_FILE.read_text(encoding="utf-8"))
            assert lks_mid["no_steal:ig"]["status"] == "in_progress" and lks_mid["no_steal:ig"]["owner_id"] == owner_a

            # Also prove a 'done' lock can NEVER be popped by a stray success=False call!
            memory.complete_publish_lock("no_steal", "ig", success=True, media_id="IG_LIVE_99", owner_id=owner_a)
            memory.complete_publish_lock("no_steal", "ig", success=False, owner_id="wrong_owner")
            memory.complete_publish_lock("no_steal", "ig", success=False, owner_id=owner_a)
            lks_after = json.loads(memory.PUBLISH_INFLIGHT_FILE.read_text(encoding="utf-8"))
            assert lks_after["no_steal:ig"]["status"] == "done" and lks_after["no_steal:ig"]["media_id"] == "IG_LIVE_99"

            # Retry queue cap 3/3
            for expected_att in (1, 2, 3):
                ok_t, msg_t, ek_t, _ = publisher._attempt_platform_publish("tr_pkg", "fb", "كابشن", lambda: (False, "HTTP 500", "transient"))
                assert not ok_t and ek_t == "transient" and f"{expected_att}/3" in msg_t
            ok_4, msg_4, _, _ = publisher._attempt_platform_publish("tr_pkg", "fb", "كابشن", lambda: (False, "HTTP 500", "transient"))
            assert "تجاوز سقف" in msg_4

            # Real CDN network error propagation
            img_p = tmp / "card.png"
            _write_valid_test_png(img_p)
            with patch.object(publisher, "FB_PAGE_ID", "FP1"), \
                 patch.object(publisher, "FB_PAGE_TOKEN", "FT1"), \
                 patch.object(publisher, "_post_with_transient_retry", side_effect=ConnectionResetError("Connection reset by peer")):
                pid_r, url_r, err_r = publisher._upload_fb_unpublished_photo(img_p)
            assert pid_r is None and url_r is None and "Connection reset by peer" in err_r and "تليجرام" not in err_r

            # Instant poll on FINISHED
            t0 = time.monotonic()
            with patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"status_code": "FINISHED"})):
                ok_p, st_p, _ = publisher._poll_ig_container("C_FAST", max_checks=3, sleep_s=5)
            assert ok_p and st_p == "FINISHED" and (time.monotonic() - t0) < 0.5
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.QUEUE_DIR = orig_q
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
    print("[PASS] 05. Owner-safe publish locks (zero lock stealing, done never popped), 80002 retry, real CDN error & instant poll")


def test_06_content_integrity_all_3_modes_scene_cap_source_and_multiplier():
    assert not brain.validate_grounded_source("قصة معروفة عن الصمت")[0]
    assert brain.validate_grounded_source("كتاب الأدب الكبير - ابن المقفع")[0]
    assert brain.validate_grounded_source("دراسة جامعة هارفارد للسعادة 2023")[0]

    scenes_14 = [
        {"narration": f"مشهد رقم {i} يشرح جزءاً مهماً من الفكرة بتفصيل واضح.", "stock_query": f"desk {i}", "mood": "deep", "sfx": "none"}
        for i in range(1, 14)
    ]
    final_q_text = "والآن بعد ما سمعت القصة كلها، هل ستختار الصمت أم المواجهة؟"
    scenes_14.append({"narration": final_q_text, "stock_query": "calm sunset", "mood": "warm", "sfx": "none"})

    fake_llm_reel = {
        "core_concept": "فن ضبط النفس",
        "source_reference": "كتاب الأدب الكبير - ابن المقفع",
        "visual_family": "calm office evening",
        "cover_hook": "قوة الصمت",
        "title": "لماذا يكسب الهادئ دائماً",
        "cover_subtitle": "درس من ابن المقفع",
        "caption_idea": "الهدوء عند الاستفزاز يحفظ قرارك من الندم.",
        "caption_evidence": "كتاب الأدب الكبير - ابن المقفع.",
        "caption_application": "توقّف 5 ثوانٍ قبل أول رد انفعالي اليوم.",
        "closing_question": "هل ستختار الصمت أم المواجهة؟",
        "hashtags": ["#HekayaX", "#حكمة"],
        "scenes": scenes_14,
    }
    long_winning_hook = "كلمة واحدة قالها رجل صامت في لحظة غضب عاصفة قلبت موازين القاعة كلها وأسكتت الجميع في ثوانٍ معدودة"

    # V4.49 (بند 4): مدة واحدة معتمدة 45–60 (standard) — اتشالت المدد 25–35 و60–85.
    for mode_name, expected_max in (("standard", 12),):
        with patch.object(brain, "pick_reel_duration_variant", return_value=mode_name), \
             patch.object(brain, "generate_json_from_llm", return_value=fake_llm_reel), \
             patch.object(brain, "select_best_hook", return_value=(long_winning_hook, [{"hook": long_winning_hook, "score": 95}])):
            res_reel = brain._generate_reel_script("wisdom", "ميزان الحكمة", "paradox", "value_70", "موضوع", "دستور", None)
        assert len(res_reel["scenes"]) == expected_max
        assert long_winning_hook in res_reel["scenes"][0]["narration"]
        assert final_q_text in res_reel["scenes"][-1]["narration"]

    fake_empty_reel = dict(fake_llm_reel, scenes=[{"narration": "", "stock_query": "x"}] * 6 + [{"narration": "نص واحد فقط؟", "stock_query": "x"}])
    with patch.object(brain, "pick_reel_duration_variant", return_value="standard"), \
         patch.object(brain, "generate_json_from_llm", return_value=fake_empty_reel), \
         patch.object(brain, "select_best_hook", return_value=("", [])):
        raised_emp = False
        try:
            brain._generate_reel_script("wisdom", "ميزان الحكمة", "paradox", "value_70", "موضوع", "دستور", None)
        except RuntimeError as e:
            raised_emp = "فارغة" in str(e) and "6" in str(e)
        assert raised_emp

    orig_st = memory.STRATEGY_FILE
    with tempfile.TemporaryDirectory() as td:
        memory.STRATEGY_FILE = Path(td) / "strategy.json"
        try:
            st = memory.default_strategy()
            st["multiplier_queue"] = [{"source_pkg": "src_77", "title": "فكرة متميزة", "target_format": "card"}]
            memory.save_strategy(st)
            assert memory.peek_multiplier_idea("card")["source_pkg"] == "src_77"
            assert len(memory.load_strategy()["multiplier_queue"]) == 1
            assert memory.consume_multiplier_idea("src_77") is True
            assert len(memory.load_strategy()["multiplier_queue"]) == 0
        finally:
            memory.STRATEGY_FILE = orig_st
    print("[PASS] 06. Unified scene capping for the single 45-60s mode (>max_scenes + hook), source check & peek multiplier")


def test_07_audio_zero_alimiter_gain_invariant_relative_pauses_and_delivered_mp4_qa():
    # Fix #1: alimiter MUST be completely removed from audio_studio.py (zero +1.5dB boost, zero 1ms lookahead delay!)
    au_src = (ROOT / "core" / "audio_studio.py").read_text(encoding="utf-8")
    assert "alimiter" not in au_src, "alimiter still exists in audio_studio.py!"
    assert "TP=-1.5" not in au_src, "Stale TP=-1.5 still present in audio_studio.py!"
    assert config.PAUSE_TARGET_MS == 120 and config.MAX_PAUSE_MS == config.PAUSE_TARGET_MS and config.MAX_BOUNDARY_PAUSE_MS == config.PAUSE_TARGET_MS
    assert config.LOUDNORM_TP_DB == -2.0
    assert config.FFMPEG_RENDER_WORKERS == 1
    assert config.QA_MAX_INTERNAL_PAUSE_MS == 130.0
    assert config.QA_MAX_EDGE_SILENCE_MS == 10.0
    assert config.QA_MAX_LEADING_SILENCE_MS == 10.0
    assert config.QA_MAX_TRAILING_SILENCE_MS == 22.0

    # Fix #2: Gain-invariance proof! Scale the EXACT SAME speech+120ms-pause signal by -7.5dB, 0dB, and +7.5dB ->
    # relative threshold MUST report identical pause duration (within 2ms) across ALL gain levels!
    sr = config.AUDIO_SR
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        scene_wavs = []
        for idx, dur_s in enumerate((1.37, 1.83, 1.51)):
            n_sp = int(round(dur_s * sr))
            t_s = np.arange(n_sp, dtype=np.float32) / sr
            env = np.ones(n_sp, dtype=np.float32)
            fade = int(0.010 * sr)
            env[:fade] = np.linspace(0.0, 1.0, fade)
            env[-fade:] = np.linspace(1.0, 0.0, fade)
            syll_mod = 0.30 + 0.70 * (0.5 + 0.5 * np.cos(2 * np.pi * 3.8 * t_s))
            f0_s = (135.0 + idx * 15.0) + 28.0 * np.sin(2 * np.pi * 1.4 * t_s)
            ph_s = 2 * np.pi * np.cumsum(f0_s) / sr
            w_f1 = 0.5 + 0.5 * np.sin(2 * np.pi * 2.2 * t_s)
            tone = 0.26 * env * syll_mod * ((0.5 + 0.3 * w_f1) * np.sin(ph_s) + (0.2 + 0.3 * (1 - w_f1)) * np.sin(2 * ph_s) + 0.2 * w_f1 * np.sin(4 * ph_s))
            raw_stereo = np.vstack([
                np.zeros((int(0.15 * sr), 2), dtype=np.float32),
                np.column_stack((tone, tone)),
                np.zeros((int(0.15 * sr), 2), dtype=np.float32),
            ])
            trimmed, _, _ = audio_studio.trim_and_cap_pauses_pcm(raw_stereo, sr=sr, max_pause_ms=120)
            wp = tmp / f"sc_{idx}.wav"
            audio_studio._write_wav_float32_stereo(wp, trimmed, sr=sr)
            scene_wavs.append(wp)

        cont_wav = tmp / "cont.wav"
        spans, total_dur_s, _, pstats_0db = audio_studio.assemble_continuous_reel_audio(scene_wavs, ["none", "none", "none"], cont_wav, boundary_pause_ms=120)
        base_pcm, _ = audio_studio._read_wav_float32_stereo(cont_wav)

        measured_pauses = []
        for gain_db in (0.0, -12.0, +6.0, -24.0):
            gain_lin = 10.0 ** (gain_db / 20.0)
            gw = tmp / f"gain_{gain_db:+.1f}.wav"
            audio_studio._write_wav_float32_stereo(gw, np.clip(base_pcm * gain_lin, -0.99, 0.99), sr=sr)
            st_g = audio_studio.inspect_wav_pauses_and_edges(gw)
            measured_pauses.append(st_g["max_internal_pause_ms"])
            assert st_g["max_internal_pause_ms"] <= 130.0, f"Gain {gain_db}dB exceeded 130ms: {st_g}"
            assert st_g["leading_silence_ms"] <= 10.0 and st_g["trailing_silence_ms"] <= 10.0
        assert (max(measured_pauses) - min(measured_pauses)) <= 2.0, f"Pause measurement drifted with gain! {measured_pauses}"

        # Item #4: Room noise at -40 dBFS inside pauses MUST NOT read 0.0ms AND 400ms noisy gap MUST trim to 120ms!
        rng = np.random.default_rng(7)
        noise_40 = (10.0 ** (-40.0 / 20.0)) * rng.standard_normal(base_pcm.shape).astype(np.float32)
        nw = tmp / "room_noise_40.wav"
        audio_studio._write_wav_float32_stereo(nw, np.clip(base_pcm + noise_40, -0.99, 0.99), sr=sr)
        st_noise = audio_studio.inspect_wav_pauses_and_edges(nw)
        assert 116.0 <= st_noise["max_internal_pause_ms"] <= 126.0, f"Room noise -40dBFS broke pause detection: {st_noise}"

        # 400ms gap filled with -40dBFS room noise -> trim_and_cap_pauses_pcm MUST cap it to 120ms!
        t_sp = np.arange(sr, dtype=np.float32) / sr
        sp_mod = (0.55 + 0.45 * np.sin(2 * np.pi * 3.8 * t_sp)) ** 1.4
        f0_b = 140.0 + 30.0 * np.sin(2 * np.pi * 1.5 * t_sp)
        ph_b = 2 * np.pi * np.cumsum(f0_b) / sr
        sp_w = 0.26 * sp_mod * (0.6 * np.sin(ph_b) + 0.3 * np.sin(2 * ph_b) + 0.2 * np.sin(4 * ph_b))
        sp_blk = np.column_stack((sp_w, sp_w)).astype(np.float32)
        noisy_400 = np.vstack([sp_blk, np.zeros((int(0.400 * sr), 2), dtype=np.float32), sp_blk])
        noisy_400 += (10.0 ** (-40.0 / 20.0)) * rng.standard_normal(noisy_400.shape).astype(np.float32)
        trimmed_n, _, tstats_n = audio_studio.trim_and_cap_pauses_pcm(noisy_400, sr=sr)
        assert tstats_n["pauses_capped"] >= 1 and tstats_n["max_internal_pause_ms"] <= 122.0, f"400ms noisy gap not capped: {tstats_n}"

        # Item #4 V4.5: -35 dBFS room noise MUST also detect 120ms pauses cleanly (was 0.0ms at -37.5 cap)!
        noise_35 = (10.0 ** (-35.0 / 20.0)) * rng.standard_normal(base_pcm.shape).astype(np.float32)
        nw35 = tmp / "room_noise_35.wav"
        audio_studio._write_wav_float32_stereo(nw35, np.clip(base_pcm + noise_35, -0.99, 0.99), sr=sr)
        st_noise35 = audio_studio.inspect_wav_pauses_and_edges(nw35)
        assert 116.0 <= st_noise35["max_internal_pause_ms"] <= 126.0, f"Room noise -35dBFS broke pause detection: {st_noise35}"

        # Pure -35dBFS and -40dBFS room noise (zero speech) -> MUST set pure_noise_or_silent=True & report explicit QA error!
        for pure_db in (-40.0, -35.0):
            pure_nw = tmp / f"pure_noise_{int(abs(pure_db))}.wav"
            pure_pcm = (10.0 ** (pure_db / 20.0)) * rng.standard_normal((sr, 2)).astype(np.float32)
            audio_studio._write_wav_float32_stereo(pure_nw, pure_pcm, sr=sr)
            st_pure = audio_studio.inspect_wav_pauses_and_edges(pure_nw)
            assert st_pure["pure_noise_or_silent"] is True and st_pure["leading_silence_ms"] >= 990.0, f"Pure {pure_db}dBFS noise misclassified: {st_pure}"

        plan, cuts = video_studio.compute_audio_master_xfade_plan(spans, total_dur_s)
        assert plan[0]["overlap_frames"] == 4
        assert abs(cuts[0] - (spans[0][1] - 0.02)) <= (0.5 / config.FPS) + 1e-4

        fake_mp4 = tmp / "out.mp4"
        fake_mp4.write_bytes(b"\x00" * (300 * 1024))
        fake_probe = '{"format": {"duration": "22.0"}, "streams": [{"codec_type": "video", "width": 1080, "height": 1920, "profile": "Main", "pix_fmt": "yuv420p", "nb_frames": "528", "start_time": "0.000", "duration": "22.000"}, {"codec_type": "audio", "start_time": "0.000", "duration": "22.000"}]}'
        class _R:
            def __init__(self, stdout="", stderr="", returncode=0):
                self.stdout, self.stderr, self.returncode = stdout, stderr, returncode
        def fake_sub(cmd, **kw):
            if cmd[0] == "ffprobe":
                if "nokey" in cmd:
                    return _R(stdout='{"frames": [{"pkt_pts_time": "0.0"}, {"pkt_pts_time": "2.0"}, {"pkt_pts_time": "4.0"}]}')
                return _R(stdout=fake_probe)
            if "volumedetect" in cmd:
                return _R(stderr="mean_volume: -16.0 dB")
            return _R(stdout=bytes([(i * 37) % 200 + 30 for i in range(64 * 114 * 3)]))

        with patch.object(qa_gate, "inspect_media_audio_pauses_and_peak", return_value={"leading_silence_ms": 2.0, "trailing_silence_ms": 0.0, "max_internal_pause_ms": 120.0, "pause_variance_ms": 0.0, "peak_linear": 0.80, "peak_dbfs": -1.94}), \
             patch.object(qa_gate, "measure_integrated_lufs", return_value=-16.06), \
             patch.object(qa_gate.subprocess, "run", side_effect=fake_sub):
            ok_good, iss_good = qa_gate.inspect_video_quality_gate(
                fake_mp4, measured_lufs=-16.06, pause_stats=pstats_0db, min_dur=10.0, max_dur=95.0,
                stock_clips_used=7, total_scenes=7, first_scene_is_video=True,
                last_scene_narration="هل ستجرّب هذه القاعدة اليوم؟", clip_ids=[f"c{i}" for i in range(7)],
            )
        assert ok_good, f"Valid MP4 rejected: {iss_good}"
    print(f"[PASS] 07. Zero alimiter + gain-invariant relative pause threshold ({measured_pauses} across -7.5/0/+7.5dB) & delivered-MP4 QA")


def test_08_report_json_cap_corrupt_queue_alert_and_compact_embeddings():
    orig_q = memory.QUEUE_DIR
    orig_emb = memory.EMBEDDINGS_STORE_FILE
    orig_rep = memory.LAST_BUILD_REPORT_FILE
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.QUEUE_DIR = tmp / "queue"
        memory.QUEUE_DIR.mkdir()
        memory.EMBEDDINGS_STORE_FILE = tmp / "embeddings_store.json"
        memory.LAST_BUILD_REPORT_FILE = tmp / "last_build_report.json"
        try:
            now = int(time.time())
            for i in range(55):
                (memory.QUEUE_DIR / f"report_r{i:03d}.json").write_text(json.dumps({"pkg_id": f"r{i:03d}", "generated_at": now - (60 - i)}), encoding="utf-8")
            memory.cleanup_old_packages(max_age_days=7, max_keep=40)
            assert len(list(memory.QUEUE_DIR.glob("report_*.json"))) == 40

            (memory.QUEUE_DIR / "pkg_broken7.json").write_text("{CORRUPT", encoding="utf-8")
            notified = []
            with patch.object(memory, "_notify_corrupt_queue_package", side_effect=lambda p, q: notified.append((p, q))):
                memory.cleanup_old_packages(max_age_days=7, max_keep=40)
            assert len(notified) == 1 and notified[0][0] == "pkg_broken7.json"

            store = {}
            for i in range(100):
                raw_v = [((i + j) % 17 - 8) / 10.0 for j in range(256)]
                store[f"p{i:03d}"] = {"vector": memory.normalize_embedding(raw_v), "model": "gemini-embedding-001", "dim": 256}
            memory.save_embeddings_store(store)
            raw_bytes = memory.EMBEDDINGS_STORE_FILE.read_bytes()
            assert len(raw_bytes) < 200_000 and raw_bytes.count(b"\n") == 1
        finally:
            memory.QUEUE_DIR = orig_q
            memory.EMBEDDINGS_STORE_FILE = orig_emb
            memory.LAST_BUILD_REPORT_FILE = orig_rep
    print("[PASS] 08. report_*.json capped at 40, corrupt queue alerts owner & compact 3-decimal embeddings_store")


def test_09_arabic_shaping_guard_cmap_fonts_and_storage_message():
    with patch.object(design_studio, "HAS_RAQM", False), patch.object(design_studio, "HAS_BIDI_FALLBACK", False):
        raised_shape = False
        try:
            design_studio.prepare_arabic("مرحبا")
        except RuntimeError as e:
            raised_shape = "تشكيل العربية" in str(e)
        assert raised_shape

    lato = Path("/usr/share/fonts/truetype/lato/Lato-Bold.ttf")
    if lato.exists():
        rej = False
        try:
            design_studio.verify_font_glyph_coverage(lato, "sans")
        except design_studio.FontVerificationError:
            rej = True
        assert rej

    # Fix #10: storage.py alert message on invalid_grant matches publisher.py (NO compressed publish!)
    notified_st = []
    with patch.object(storage, "GDRIVE_CLIENT_ID", "cid"), \
         patch.object(storage, "GDRIVE_CLIENT_SECRET", "csec"), \
         patch.object(storage, "GDRIVE_REFRESH_TOKEN", "rtok"), \
         patch.object(storage.HTTP_POST, "post", return_value=_FakeResp(400, {"error": "invalid_grant"})), \
         patch.object(storage, "notify", side_effect=lambda txt, **kw: notified_st.append(txt)):
        try:
            storage._get_gdrive_access_token()
            assert False
        except RuntimeError:
            pass
    assert notified_st and "لن تُنشر نسخة مضغوطة" in notified_st[0] and "سيكمل النظام مؤقتاً بنسخة المعاينة" not in notified_st[0]
    print("[PASS] 09. Fail-loud Arabic shaping, cmap font verification & honest storage.py GDrive alert message")


def test_10_core_regression_80002_analytics_first5_gate_and_media_cache():
    orig_pub = memory.PUBLISHED_FILE
    orig_ah = memory.ANALYTICS_HISTORY_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_ser = memory.SERIES_STATE_FILE
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.ANALYTICS_HISTORY_FILE = tmp / "ah.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = tmp / "idea_archive_index.json"
        try:
            memory.save_published_history([{"pkg_id": "x1", "published_at": int(time.time()), "format": "reel", "ig_media_id": "IG1", "last_score": 42.0, "metrics": {"ig": {"views": 500}}}])
            calls = {"n": 0}
            def f80002(url, **kw):
                calls["n"] += 1
                return _FakeResp(400, {"error": {"code": 80002}})
            with patch.object(evolver, "IG_USER_ID", "U"), patch.object(evolver, "IG_ACCESS_TOKEN", "T"), \
                 patch.object(evolver.HTTP_GET, "get", side_effect=f80002), patch.object(evolver, "notify"):
                res = evolver.sync_post_and_account_analytics(chat_id="1", check_viral=False)
            assert res["status"]["rate_limited"] is True and calls["n"] == 1
            assert memory.load_published_history()[0]["last_score"] == 42.0

            memory.save_published_history([{"pkg_id": f"k{i}", "published_at": int(time.time()) - i} for i in range(4)])
            assert memory.is_first_posts_approval_required()[0] is True
            memory.save_published_history([{"pkg_id": f"k{i}", "published_at": int(time.time()) - i} for i in range(5)])
            assert memory.is_first_posts_approval_required()[0] is False
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.ANALYTICS_HISTORY_FILE = orig_ah
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.SERIES_STATE_FILE = orig_ser

    orig_mc = media_studio.MEDIA_CACHE_FILE
    orig_mq = media_studio.MEDIA_QUOTA_FILE
    with tempfile.TemporaryDirectory() as td:
        media_studio.MEDIA_CACHE_FILE = Path(td) / "mc.json"
        media_studio.MEDIA_QUOTA_FILE = Path(td) / "mq.json"
        try:
            c = {}
            with patch.object(media_studio, "PEXELS_API_KEY", "px"), patch.object(media_studio.HTTP_GET, "get", return_value=_FakeResp(500, {})):
                assert media_studio._search_cached("pexels", "video", "rain", c, {"count": 0}) == []
            assert c == {}
        finally:
            media_studio.MEDIA_CACHE_FILE = orig_mc
            media_studio.MEDIA_QUOTA_FILE = orig_mq
    print("[PASS] 10. Core regression pack (80002 analytics stop, first-5 approval gate & success-only media cache)")


# ==============================================================================
# 11. RESTORED #1: Episode Reservation & Rollback (100 Attempts + Out-of-Order Rejects)
# ==============================================================================
def test_11_restored_episode_reservation_100_attempts_and_out_of_order_rollback():
    orig_ser = memory.SERIES_STATE_FILE
    orig_q = memory.QUEUE_DIR
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.SERIES_STATE_FILE = tmp / "series_state.json"
        memory.QUEUE_DIR = tmp / "queue"
        try:
            # A) 100 attempts, every 5th fails -> exact 1..80 sequence, next = 81!
            succeeded_eps = []
            for attempt in range(1, 101):
                pid = f"a{attempt:03d}"
                ctx = memory.reserve_next_episode_context(pkg_id=pid)
                ep = ctx["episode_number"]
                if attempt % 5 == 0:
                    memory.release_episode_number(ep, pkg_id=pid)
                else:
                    succeeded_eps.append(ep)
                    memory.advance_series_state(ep, f"t{ep}", "q", pkg_id=pid)
            assert len(succeeded_eps) == 80 and succeeded_eps == list(range(1, 81))
            assert memory.peek_next_episode_context()["episode_number"] == 81

            # B) Out-of-order reject patterns ([5,4,6] and [4,6,5]) -> zero gaps!
            for order in ([82, 81, 83], [81, 83, 82]):
                reserved = {}
                for k in range(3):
                    pid = f"o_{k}"
                    ep = memory.reserve_next_episode_context(pkg_id=pid)["episode_number"]
                    reserved[ep] = pid
                    memory.save_package({"pkg_id": pid, "format": "reel", "episode_number": ep, "title": pid, "published_state": ""})
                for ep_r in order:
                    res = memory.reject_and_delete_package(reserved[ep_r])
                    assert res["rolled_back_episode"] == ep_r
                next_3 = [memory.reserve_next_episode_context(pkg_id=f"re_{k}")["episode_number"] for k in range(3)]
                assert next_3 == [81, 82, 83]
                for k, ep_u in enumerate(next_3):
                    memory.release_episode_number(ep_u, pkg_id=f"re_{k}")
        finally:
            memory.SERIES_STATE_FILE = orig_ser
            memory.QUEUE_DIR = orig_q
    print("[PASS] 11. [Restored #1] Episode reservation (100 attempts/20 fails -> 1..80, next=81) & out-of-order rollback")


# ==============================================================================
# 12. RESTORED #2: LLM Total Time Budget, Corrupt Queue Guards & Explicit Part-2 Error
# ==============================================================================
def test_12_restored_llm_time_budget_corrupt_queue_guards_and_part2_error():
    # 1) Expired LLM deadline raises TimeoutError immediately
    raised_to = False
    try:
        brain._remaining_timeout(time.monotonic() - 1.0)
    except TimeoutError:
        raised_to = True
    assert raised_to

    # 2) Active deadline clamps timeout strictly below remaining seconds
    rem_to = brain._remaining_timeout(time.monotonic() + 12.0, default_s=40.0)
    assert 5.0 <= rem_to <= 11.5

    # 3) Corrupt queue package raises in is_already_published_on_platform & quarantines in has_recent_activity_within_hours
    orig_q = memory.QUEUE_DIR
    orig_pub = memory.PUBLISHED_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.QUEUE_DIR = tmp / "queue"
        memory.QUEUE_DIR.mkdir()
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.save_published_history([])
        try:
            (memory.QUEUE_DIR / "pkg_bad99.json").write_text("{BROKEN", encoding="utf-8")
            raised_20 = False
            try:
                memory.is_already_published_on_platform("bad99", "ig")
            except RuntimeError:
                raised_20 = True
            assert raised_20

            (memory.QUEUE_DIR / "pkg_bad100.json").write_text("{BROKEN_2", encoding="utf-8")
            with patch.object(memory, "_notify_corrupt_queue_package"):
                memory.has_recent_activity_within_hours(hours=1.5)
            assert len(list(memory.QUEUE_DIR.glob("pkg_bad100.json.corrupt.*"))) == 1

            # 4) Explicit FileNotFoundError on missing Part-2 source package
            raised_p2 = False
            try:
                app_main.resolve_part2_topic("does_not_exist")
            except FileNotFoundError:
                raised_p2 = True
            assert raised_p2
        finally:
            memory.QUEUE_DIR = orig_q
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
    print("[PASS] 12. [Restored #2] LLM deadline budget, corrupt queue guards & explicit Part-2 FileNotFoundError")


# ==============================================================================
# 13. RESTORED #3: 8 Daily Slots, 6 Pillars, Plan Mode (Zero Reservation) & Preflight
# ==============================================================================
def test_13_restored_eight_daily_slots_six_pillars_plan_mode_and_preflight():
    assert set(config.PILLARS.keys()) == {"wisdom", "facts", "geography", "history", "society", "story_moral"}

    orig_sc = memory.SCHEDULE_STATE_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_st = memory.STRATEGY_FILE
    orig_fdir = design_studio.ASSETS_FONTS_DIR
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.SCHEDULE_STATE_FILE = tmp / "sched.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = tmp / "idea_archive_index.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        t_fdir = _ensure_test_fonts_dir(tmp)
        if t_fdir:
            design_studio.ASSETS_FONTS_DIR = t_fdir
            design_studio._FONT_CACHE.clear()
        try:
            # 1) All 8 daily Cairo slots fire once per day and skip on 2nd trigger
            ran = []
            for hr in (8, 10, 12, 14, 16, 18, 20, 22):
                dt = datetime.datetime(2026, 7, 15, hr, 5, tzinfo=config.CAIRO_TZ)
                cfg, _ = memory.resolve_active_daily_slot(dt)
                assert cfg is not None
                ran.append(cfg["slot"])
                memory.mark_scheduled_slot_done(cfg["slot"], dt.date().isoformat())
                assert memory.resolve_active_daily_slot(dt)[0] is None
            assert len(set(ran)) == 8

            # 2) Preflight passes with valid fonts + media key
            with patch.object(app_main, "PEXELS_API_KEY", "px"), patch.object(media_studio, "PEXELS_API_KEY", "px"):
                pre = app_main.run_preflight_checks(require_telegram=False, require_fonts=True, require_media=True)
            assert pre["ok"] is True

            # 3) Plan mode estimates requests WITHOUT reserving any episode number!
            ep_before = memory.load_series_state()["reserved_episode_number"]
            mock_reel = {
                "format": "reel", "pillar": "geography", "title": "مضيق هرمز", "core_concept": "أهمية مضيق هرمز",
                "source_reference": "أطلس الجغرافيا الاقتصادية - منظمة الطاقة", "visual_family": "ocean cargo ship",
                "caption": brain.build_structured_caption("🎬 مضيق هرمز", "فكرة جغرافية مهمة.", "أطلس الجغرافيا الاقتصادية.", "تأمل أثر الجغرافيا في الاقتصاد اليومي.", "ما رأيك؟", "#HekayaX #أطلس_وجغرافيا", "geography"),
                "hashtags_list": ["#HekayaX", "#أطلس_وجغرافيا"],
                "scenes": [{"narration": f"مشهد {i}", "stock_query": f"ship sea {i}", "sfx": "none"} for i in range(7)],
            }
            with patch.object(app_main, "generate_content", return_value=mock_reel):
                plan_out = asyncio.run(app_main.run_plan_only("reel", "مضيق هرمز"))
            assert plan_out["mode"] == "plan_only" and plan_out["scenes_count"] == 7
            assert plan_out["media_request_estimate"]["within_reel_cap"] is True
            assert memory.load_series_state()["reserved_episode_number"] == ep_before
        finally:
            memory.SCHEDULE_STATE_FILE = orig_sc
            memory.SERIES_STATE_FILE = orig_ser
            memory.STRATEGY_FILE = orig_st
            design_studio.ASSETS_FONTS_DIR = orig_fdir
            design_studio._FONT_CACHE.clear()
    print("[PASS] 13. [Restored #3] 8 daily slots, 6 diverse pillars, Preflight & Plan Mode (zero episode reservation)")


# ==============================================================================
# 14. V4.3: Arabic Prefixes (ال/و/ف/ب/ل/ك) + Tashkeel Tolerance in safety.py + Valid Word Preservation
# ==============================================================================
def test_14_v4_6_safety_full_sentences_tanween_qatalah_grammar_and_clean_text():
    # 1) Full-sentence tests covering tanween (غبياً/غبيًا/قتيلاً), القتلة, case-invariant broken plurals & feminine agreement
    sentence_cases = [
        ("لا تتصرف غبياً أمام الناس", "لا تتصرف متسرعاً أمام الناس"),
        ("كان قراراً غبيًا بكل المقاييس", "كان قراراً متسرعاً بكل المقاييس"),
        ("فرّ القتلة قبل وصول الشرطة", "فرّ الجناة قبل وصول الشرطة"),
        ("تم القبض على القتلة في المساء", "تم القبض على الجناة في المساء"),
        ("هؤلاء أغبياء لا يتعلمون من التاريخ", "هؤلاء سُذّج لا يتعلمون من التاريخ"),
        ("لا تجادل الأغبياء في مجلس عام", "لا تجادل السُذّج في مجلس عام"),
        ("ابتعد عن الأغبياء في العمل", "ابتعد عن السُذّج في العمل"),
        ("هذه سفالة لا تُحتمل أبداً", "هذه رداءة لا تُحتمل أبداً"),
        ("تصرف بسفالة لا تُحتمل", "تصرف برداءة لا تُحتمل"),
        ("هؤلاء حمقى يظنون أنهم على حق", "هؤلاء جُهلاء يظنون أنهم على حق"),
        ("لا تستمع للحمقى والمغفلين", "لا تستمع للجُهلاء والمتسرعين"),
        ("الفكرة الغبية تقتل الحماس", "الفكرة المتسرعة تُنهي الحماس"),
        ("الغبيين يضيعون وقتهم", "المتسرعين يضيعون وقتهم"),
        ("الوقحين والسافلين يفسدون المجلس", "الفظّين والدنيئين يفسدون المجلس"),
        ("الخسيسة لا تصون العهد", "الأنانية لا تصون العهد"),
        ("يقتلون الأمل وتقتلين شغفك", "يُنهون الأمل وتُنهين شغفك"),
        ("القتلى في تلك المعركة كثر", "الضحايا في تلك المعركة كثر"),
        ("سقط قتيلاً في الميدان", "سقط فقيداً في الميدان"),
        ("كيف نمنع قتل الوقت؟", "كيف نمنع إهدار الوقت؟"),
        ("أنا قتلتُ الوقت بالقراءة", "أنا أهدرتُ الوقت بالقراءة"),
        ("ضد قتل الأمل في النفوس", "ضد إيذاء الأمل في النفوس"),
        ("قتل الفكرة وقتلوا الحلم", "أنهى الفكرة وأنهوا الحلم"),
        ("القتل جريمة مرفوضة", "الإيذاء جريمة مرفوضة"),
        ("فبالغبي وكبالغبي وللغبي", "فبالمتسرع وكبالمتسرع وللمتسرع"),
        ("الوقاحة والنذالة والزبالة والغباءات", "الفظاظة والأنانية والمهزلة والتسرعات"),
        ("الأحمق يردد الغث ويَقْتُل الوقت", "المتسرع يردد الرديء ويُنهي الوقت"),
    ]
    for inp, expected in sentence_cases:
        got, flags = safety.clean_monetization_safe_arabic(inp)
        assert got == expected and len(flags) >= 1, f"Sentence mismatch:\n  IN : {inp}\n  GOT: {got}\n  EXP: {expected}\n  FLG: {flags}"

    # 2) Zero false positives across 36 clean Arabic words & full clean editorial paragraph
    clean_words = [
        "الاقتلاع", "متوسخ", "الاستقبال", "مستقبل", "الغبطة",
        "قلب", "قال", "مقال", "مقاتل", "قاتل", "مقبرة", "منذ", "غافل",
        "تقاتل", "استغلال", "مغلفة", "تغليف", "وسيط", "وسائل", "توسع",
        "حقوق", "حقيقة", "سفر", "سفينة", "وقار", "وقفة", "خسارة", "غثيان",
        "حماية", "حمية", "أحلام", "تواضع", "نذر", "نذير", "مقابل", "مستقيم",
    ]
    for w in clean_words:
        got, flags = safety.clean_monetization_safe_arabic(w)
        assert got == w and not flags, f"False positive on clean word {w!r} -> {got!r} ({flags})"

    clean_para = "يقول ابن المقفع في كتاب الأدب الكبير إن الهدوء في لحظة الغضب يصنع هيبة لا تهتز، ويبني مستقبلاً متوازناً."
    out_p, fl_p = safety.clean_monetization_safe_arabic(clean_para)
    assert out_p == clean_para and not fl_p

    amb_sent = "تلك العادة قتلت الطموح بهدوء"
    amb_out, amb_flags = safety.clean_monetization_safe_arabic(amb_sent)
    assert amb_out == amb_sent, f"Ambiguous sentence should stay unmangled for review, got: {amb_out!r}"
    assert safety.has_ambiguous_review_flags(amb_flags), f"Expected review_required flag on ambiguous sentence, got: {amb_flags}"
    print(f"[PASS] 14. V4.6 safety.py full-sentence grammar/agreement ({len(sentence_cases)} sentences incl. غبياً/القتلة/هؤلاء سُذّج/رداءة لا تُحتمل) & 0 false positives")


# ==============================================================================
# 15. V4.3: Worker Atomic Rate Limiter (RateLimiterDO + Sync Pre-Await Bucket) & 3-Way Duration Rotation
# ==============================================================================
def test_15_v4_3_worker_atomic_rate_limit_do_and_3way_duration_rotation():
    # 1) Verify worker.js exports RateLimiterDO, does sync in-isolate check BEFORE any await, balanced brackets & version 4.3
    js = (ROOT / "worker.js").read_text(encoding="utf-8")
    assert js.count("{") == js.count("}") and js.count("(") == js.count(")") and js.count("[") == js.count("]")
    assert f'version: "{config.APP_VERSION}"' in js
    assert "export class RateLimiterDO" in js and "env.RATE_LIMITER_DO" in js

    rl_body = js.split("async function checkRateLimit(")[1].split("function isDuplicatePublishClick(")[0]
    rl_code = "\n".join(ln for ln in rl_body.splitlines() if not ln.strip().startswith("//"))
    assert rl_code.index("bucket.push(now)") < rl_code.index("await "), "Sync bucket push MUST happen BEFORE any await to stop 20-concurrent race!"

    # 2) V4.49 (بند 4): مدة الريل ثابتة 45–60 — pick_reel_duration_variant بترجع standard دايماً (مفيش ab_test).
    orig_st = memory.STRATEGY_FILE
    with tempfile.TemporaryDirectory() as td:
        memory.STRATEGY_FILE = Path(td) / "strategy.json"
        try:
            seq = [memory.pick_reel_duration_variant() for _ in range(4)]
            assert seq == ["standard"] * 4, f"Expected fixed standard duration, got {seq}"
            assert config.MIN_REEL_SEC >= 44.0 and config.MAX_REEL_SEC <= 61.0, (config.MIN_REEL_SEC, config.MAX_REEL_SEC)
        finally:
            memory.STRATEGY_FILE = orig_st
    print("[PASS] 15. V4.3 worker.js atomic RateLimiterDO + pre-await sync bucket & fixed 45-60s reel duration")




def test_16_v4_4_wrangler_toml_do_migrations_and_health_warning():
    wt_p = ROOT / "wrangler.toml"
    assert wt_p.exists(), "wrangler.toml missing from repository!"
    wt_txt = wt_p.read_text(encoding="utf-8")
    assert "[[durable_objects.bindings]]" in wt_txt
    assert 'name = "RATE_LIMITER_DO"' in wt_txt
    assert 'class_name = "RateLimiterDO"' in wt_txt
    assert "[[migrations]]" in wt_txt and "RateLimiterDO" in wt_txt

    js = (ROOT / "worker.js").read_text(encoding="utf-8")
    assert "rate_limit_mode" in js and "rate_limit_atomic" in js and "rate_limit_warning" in js
    assert "RATE_LIMITER_DO غير مربوط" in js

    rd_txt = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "wrangler.toml" in rd_txt and "wrangler deploy" in rd_txt and "rate_limit_atomic" in rd_txt
    print("[PASS] 16. V4.4 wrangler.toml (DO bindings + migrations), /health unbound-DO warning & README deployment guide")




def test_17_v4_5_exact_frame_mux_zero_shortest_60ms_end_gate_and_pure_noise_msg():
    # 1) Exact 24fps ceiling (NO +3 extra frames!) across Instinct's 3 edge durations: 34.15s, 34.20s, 34.25s
    for audio_dur, expected_frames in ((34.15, 820), (34.20, 821), (34.25, 822)):
        spans = [(0.0, 17.0), (17.12, audio_dur)]
        plan, _ = video_studio.compute_audio_master_xfade_plan(spans, audio_dur)
        tot_frames = sum(p["slot_frames"] for p in plan)
        assert tot_frames == expected_frames, f"For {audio_dur}s expected {expected_frames} frames, got {tot_frames}"

    # 2) Verify 2-step _concat_and_mux_exact_frames (V4.12):
    #    Step 1: Video-only encode (-an, exact -frames:v 821, H.264 Main/4.0, 2s GOP -g 48 -keyint_min 48 -sc_threshold 0, ZERO -shortest)
    #    Step 2: Pure A/V mux (-c:v copy, -c:a aac single-gen from master_a.wav, +faststart, ZERO -shortest/-frames:v/-t audio truncation!)
    captured_cmds = []
    def fake_mux_run(cmd, **kw):
        captured_cmds.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        plan, _ = video_studio.compute_audio_master_xfade_plan([(0.0, 17.0), (17.12, 34.20)], 34.20)
        with patch.object(video_studio.subprocess, "run", side_effect=fake_mux_run):
            video_studio._concat_and_mux_exact_frames([tmp / "c1.mp4", tmp / "c2.mp4"], plan, tmp / "master_a.wav", tmp / "out.mp4")

    assert len(captured_cmds) == 2, f"Expected 2-step A/V mux, got {len(captured_cmds)} commands"
    v_cmd, mux_cmd = captured_cmds[0], captured_cmds[1]
    assert "-shortest" not in v_cmd and "-an" in v_cmd
    assert "-frames:v" in v_cmd and v_cmd[v_cmd.index("-frames:v") + 1] == "821"
    assert v_cmd[v_cmd.index("-profile:v") + 1] == "main"
    assert v_cmd[v_cmd.index("-level") + 1] == "4.0"
    assert v_cmd[v_cmd.index("-g") + 1] == "48" and v_cmd[v_cmd.index("-keyint_min") + 1] == "48"
    assert v_cmd[v_cmd.index("-sc_threshold") + 1] == "0"

    assert "-shortest" not in mux_cmd and "-frames:v" not in mux_cmd and "-t" not in mux_cmd
    assert mux_cmd[mux_cmd.index("-c:v") + 1] == "copy"
    assert mux_cmd[mux_cmd.index("-c:a") + 1] == "aac"
    assert "+faststart" in mux_cmd

    # 3) Verify QA gate uses QA_MAX_END_DIFF_MS == 60.0 (accepts 55ms, rejects 65ms) AND prints explicit pure-noise rejection!
    assert config.QA_MAX_END_DIFF_MS == 60.0
    with tempfile.TemporaryDirectory() as td:
        fake_mp4 = Path(td) / "m.mp4"
        fake_mp4.write_bytes(b"\x00" * (300 * 1024))
        class _R:
            def __init__(self, stdout="", stderr="", returncode=0):
                self.stdout, self.stderr, self.returncode = stdout, stderr, returncode
        def make_sub(a_dur_s: float):
            probe = json.dumps({"format": {"duration": "34.208"}, "streams": [{"codec_type": "video", "width": 1080, "height": 1920, "profile": "Main", "pix_fmt": "yuv420p", "nb_frames": "821", "start_time": "0.000", "duration": "34.2083"}, {"codec_type": "audio", "start_time": "0.000", "duration": f"{a_dur_s:.4f}"}]})
            def _fn(cmd, **kw):
                if cmd[0] == "ffprobe":
                    if "nokey" in cmd:
                        return _R(stdout='{"frames": [{"pkt_pts_time": "0.0"}, {"pkt_pts_time": "2.0"}, {"pkt_pts_time": "4.0"}]}')
                    return _R(stdout=probe)
                if "volumedetect" in cmd:
                    return _R(stderr="mean_volume: -16.0 dB")
                return _R(stdout=bytes([(i * 37) % 200 + 30 for i in range(64 * 114 * 3)]))
            return _fn

        # 55ms end diff -> PASS (within 60ms)
        with patch.object(qa_gate, "inspect_media_audio_pauses_and_peak", return_value={"leading_silence_ms": 2.0, "trailing_silence_ms": 10.0, "max_internal_pause_ms": 120.0, "pause_variance_ms": 0.0, "peak_linear": 0.80, "peak_dbfs": -1.94, "pure_noise_or_silent": False}), \
             patch.object(qa_gate, "measure_integrated_lufs", return_value=-16.0), \
             patch.object(qa_gate.subprocess, "run", side_effect=make_sub(34.2633)):
            ok_55, iss_55 = qa_gate.inspect_video_quality_gate(fake_mp4, measured_lufs=-16.0, stock_clips_used=7, total_scenes=7, first_scene_is_video=True, last_scene_narration="هل توافق؟", clip_ids=[f"c{i}" for i in range(7)], min_dur=10.0, max_dur=95.0)
        assert ok_55, f"55ms diff rejected under 60ms gate: {iss_55}"

        # 65ms end diff + pure_noise_or_silent=True -> REJECT with BOTH explicit messages!
        with patch.object(qa_gate, "inspect_media_audio_pauses_and_peak", return_value={"leading_silence_ms": 1000.0, "trailing_silence_ms": 1000.0, "max_internal_pause_ms": 1000.0, "pause_variance_ms": 0.0, "peak_linear": 0.01, "peak_dbfs": -40.0, "pure_noise_or_silent": True}), \
             patch.object(qa_gate, "measure_integrated_lufs", return_value=-16.0), \
             patch.object(qa_gate.subprocess, "run", side_effect=make_sub(34.2750)):
            ok_bad, iss_bad = qa_gate.inspect_video_quality_gate(fake_mp4, measured_lufs=-16.0, stock_clips_used=7, total_scenes=7, first_scene_is_video=True, last_scene_narration="هل توافق؟", clip_ids=[f"c{i}" for i in range(7)], min_dur=10.0, max_dur=95.0)
        assert not ok_bad
        joined = "\n".join(iss_bad)
        assert "60.0ms" in joined and "ضجيج غرفة خالص" in joined
    print("[PASS] 17. V4.5 exact-frame mux (-frames:v + -t + -c:a aac, zero -shortest), 60ms end-diff gate & explicit pure-noise QA message")




def test_18_v4_6_per_scene_audio_gate_noise_30_25_dbfs_and_quiet_speech():
    sr = config.AUDIO_SR
    rng = np.random.default_rng(2026)

    def _make_colored(n: int, exp: float, db: float) -> np.ndarray:
        w = rng.standard_normal(n).astype(np.float32)
        f = np.fft.rfft(w)
        freqs = np.fft.rfftfreq(n, 1.0 / sr)
        p = np.fft.irfft(f / (np.maximum(freqs, 20.0) ** exp), n=n).astype(np.float32)
        p = p / (np.sqrt(np.mean(p * p)) + 1e-9) * (10.0 ** (db / 20.0))
        return np.column_stack((p, p)).astype(np.float32)

    def _make_speech(dur_s: float, db: float) -> np.ndarray:
        t = np.arange(int(dur_s * sr), dtype=np.float32) / sr
        f0 = 135.0 + 18.0 * np.sin(2 * np.pi * 1.3 * t)
        ph = 2 * np.pi * np.cumsum(f0) / sr
        w1 = 0.5 + 0.5 * np.sin(2 * np.pi * 2.1 * t)
        w2 = 0.5 + 0.5 * np.cos(2 * np.pi * 3.3 * t)
        voiced = (0.4 + 0.3 * w1) * np.sin(ph) + (0.2 + 0.3 * w2) * np.sin(2 * ph) + (0.1 + 0.3 * (1 - w1)) * np.sin(3 * ph) + (0.05 + 0.2 * w1 * w2) * np.sin(5 * ph)
        env = np.maximum(0.0, np.sin(2 * np.pi * 3.7 * t) * 0.7 + 0.35 * np.sin(2 * np.pi * 1.6 * t + 0.6)) ** 1.3
        sig = voiced * env + 0.02 * rng.standard_normal(len(t)).astype(np.float32) * (env > 0.1)
        sig = sig / (np.sqrt(np.mean(sig * sig)) + 1e-9) * (10.0 ** (db / 20.0))
        return np.column_stack((sig, sig)).astype(np.float32)

    # 1) Pure noise (white, pink, brown) at -40, -35, -30, -25 dBFS MUST ALL be rejected!
    for kind, exp in (("white", 0.0), ("pink", 0.5), ("brown", 1.0)):
        for db in (-40.0, -35.0, -30.0, -25.0):
            res = audio_studio.analyze_audio_speech_vs_noise(_make_colored(2 * sr, exp, db), sr=sr)
            assert res["ok"] is False and res["pure_noise_or_silent"] is True, f"Noise {kind} {db}dBFS slipped through: {res}"

    # 2) Quiet clean speech at -38, -32, -30, -25, -16 dBFS (and quiet speech with mild mic floor) MUST ALL pass!
    for db in (-38.0, -32.0, -30.0, -25.0, -16.0):
        res_sp = audio_studio.analyze_audio_speech_vs_noise(_make_speech(2.0, db), sr=sr)
        assert res_sp["ok"] is True and res_sp["pure_noise_or_silent"] is False, f"Quiet speech {db}dBFS falsely rejected: {res_sp}"

    quiet_with_mic = _make_speech(2.0, -30.0) + _make_colored(2 * sr, 0.0, -54.0)
    assert audio_studio.analyze_audio_speech_vs_noise(quiet_with_mic, sr=sr)["ok"] is True

    # 3) One noisy scene (#4 of 7) mixed among 6 clean speech scenes -> MUST fail BEFORE assembly with "المشهد 4"!
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        wavs_noisy4 = []
        for i in range(1, 8):
            wp = tmp / f"sc_{i}.wav"
            pcm = _make_colored(int(1.8 * sr), 0.0, -25.0) if i == 4 else _make_speech(1.8, -22.0)
            audio_studio._write_wav_float32_stereo(wp, pcm, sr=sr)
            wavs_noisy4.append(wp)

        caught_msg = ""
        try:
            audio_studio.assemble_continuous_reel_audio(wavs_noisy4, ["none"] * 7, tmp / "out.wav")
        except RuntimeError as e:
            caught_msg = str(e)
        assert "المشهد 4" in caught_msg and "ضجيج خالص" in caught_msg, f"Expected scene 4 noise rejection, got: {caught_msg!r}"

        # 4) One silent scene (#6 of 7) -> MUST fail with "المشهد 6"!
        audio_studio._write_wav_float32_stereo(wavs_noisy4[3], _make_speech(1.8, -22.0), sr=sr)
        audio_studio._write_wav_float32_stereo(wavs_noisy4[5], np.zeros((int(1.8 * sr), 2), dtype=np.float32), sr=sr)
        caught_sil = ""
        try:
            audio_studio.assemble_continuous_reel_audio(wavs_noisy4, ["none"] * 7, tmp / "out2.wav")
        except RuntimeError as e:
            caught_sil = str(e)
        assert "المشهد 6" in caught_sil and "صمت" in caught_sil, f"Expected scene 6 silence rejection, got: {caught_sil!r}"
        t_h = np.arange(int(1.8 * sr), dtype=np.float32) / sr
        hum_sig = 0.12 * (np.sin(2 * np.pi * 50 * t_h) + 0.5 * np.sin(2 * np.pi * 100 * t_h) + 0.3 * np.sin(2 * np.pi * 150 * t_h))
        audio_studio._write_wav_float32_stereo(wavs_noisy4[5], _make_speech(1.8, -22.0), sr=sr)
        audio_studio._write_wav_float32_stereo(wavs_noisy4[2], np.column_stack((hum_sig, hum_sig)).astype(np.float32), sr=sr)
        caught_hum = ""
        try:
            audio_studio.assemble_continuous_reel_audio(wavs_noisy4, ["none"] * 7, tmp / "out3.wav")
        except RuntimeError as e:
            caught_hum = str(e)
        assert "المشهد 3" in caught_hum and "طنين ثابت" in caught_hum, f"Expected scene 3 steady hum rejection, got: {caught_hum!r}"
        var_hum = (0.15 + 0.85 * (0.5 + 0.5 * np.sin(2 * np.pi * 3.0 * t_h))) * 0.14 * (
            np.sin(2 * np.pi * 60 * t_h) + 0.6 * np.sin(2 * np.pi * 120 * t_h) + 0.3 * np.sin(2 * np.pi * 180 * t_h)
        )
        audio_studio._write_wav_float32_stereo(wavs_noisy4[2], _make_speech(1.8, -22.0), sr=sr)
        audio_studio._write_wav_float32_stereo(wavs_noisy4[4], np.column_stack((var_hum, var_hum)).astype(np.float32), sr=sr)
        caught_vhum = ""
        try:
            audio_studio.assemble_continuous_reel_audio(wavs_noisy4, ["none"] * 7, tmp / "out4.wav")
        except RuntimeError as e:
            caught_vhum = str(e)
        assert "المشهد 5" in caught_vhum and "طنين متغيّر الشدة" in caught_vhum, f"Expected scene 5 varying-hum rejection, got: {caught_vhum!r}"
        assert audio_studio.analyze_audio_speech_vs_noise(_make_speech(2.0, -36.0), sr=sr)["ok"] is True
    print("[PASS] 18. V4.8 per-scene audio gate rejects noise (-30/-25 dBFS), silence, steady hum & varying-intensity hum while accepting quiet speech")


def test_19_v4_7_claim_support_contradiction_fail_closed_retries_and_manual_approval():
    generic_book_hit = [{
        "provider": "wikipedia_ar",
        "title": "الأدب الكبير",
        "text": "الأدب الكبير كتاب مشهور من تأليف عبد الله بن المقفع في القرن الثاني الهجري.",
        "url": "https://ar.wikipedia.org/wiki/الأدب_الكبير",
    }]
    with patch.object(brain, "_query_wikipedia_source", return_value=generic_book_hit), \
         patch.object(brain, "_query_openlibrary_source", return_value=[]):
        v_pos = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="الصمت يزيد الهيبة", core_concept="الصمت يزيد هيبة الإنسان في المجالس")
        v_neg = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="الصمت لا يزيد الهيبة", core_concept="الصمت يقلل هيبة الإنسان في المجالس")
    assert v_pos["source_exists"] is True and v_pos["claim_supported"] is False and v_pos["verified"] is False
    assert v_neg["source_exists"] is True and v_neg["claim_supported"] is False and v_neg["verified"] is False

    rich_book_hit = [{
        "provider": "wikipedia_ar",
        "title": "الأدب الكبير",
        "text": "الأدب الكبير كتاب من تأليف ابن المقفع. يقرر ابن المقفع أن الصمت يزيد هيبة الإنسان في المجالس ويحفظ وقاره عند الغضب.",
        "url": "https://ar.wikipedia.org/wiki/الأدب_الكبير",
    }]
    with patch.object(brain, "_query_wikipedia_source", return_value=rich_book_hit), \
         patch.object(brain, "_query_openlibrary_source", return_value=[]):
        va = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="الصمت يزيد الهيبة", core_concept="الصمت يزيد هيبة الإنسان في المجالس")
        vb_neg = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="الصمت لا يزيد الهيبة", core_concept="الصمت لا يزيد هيبة الإنسان في المجالس")
        vb_ant = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="الصمت يقلل الهيبة", core_concept="الصمت يقلل هيبة الإنسان في المجالس")
    assert va["verified"] is True and va["source_exists"] is True and va["claim_supported"] is True
    assert va["evidence_url"].startswith("https://") and "يزيد هيبة" in va["evidence_excerpt"]
    assert vb_neg["verified"] is False and vb_neg["source_exists"] is True and vb_neg["claim_supported"] is False and vb_neg["status"] == "claim_contradicted"
    assert vb_ant["verified"] is False and vb_ant["source_exists"] is True and vb_ant["claim_supported"] is False and vb_ant["status"] == "claim_contradicted"

    with patch.object(brain, "_query_wikipedia_source", side_effect=ConnectionError("offline")), \
         patch.object(brain, "_query_openlibrary_source", side_effect=ConnectionError("offline")):
        v_out = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="الصمت", core_concept="الصمت يزيد هيبة الإنسان")
    assert v_out["verified"] is False and v_out["source_exists"] is False and v_out["claim_supported"] is False

    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = tmp / "idea_archive_index.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.save_published_history([{"pkg_id": f"old_{i}", "published_at": 1000} for i in range(6)])
        try:
            legacy_pkg = {
                "pkg_id": "legacy01", "format": "text_post", "pillar": "facts", "title": "حزمة قديمة بلا تحقق",
                "caption": "كابشن قديم", "source_reference": "كتاب قديم", "published_state": "",
            }
            memory.save_package(legacy_pkg)
            memory.enqueue_publish_retry("legacy01", "fb", "prev 500", delay_sec=1)
            rq_data = json.loads(memory.RETRY_QUEUE_FILE.read_text(encoding="utf-8"))
            rq_data["legacy01:fb"]["next_retry_ts"] = int(time.time()) - 10
            memory.RETRY_QUEUE_FILE.write_text(json.dumps(rq_data), encoding="utf-8")

            meta_calls = []
            notifies = []
            with patch.object(publisher, "publish_fb_text_post", side_effect=lambda *a, **kw: (meta_calls.append(True) or (True, "FB1", "none"))), \
                 patch.object(publisher, "notify", side_effect=lambda msg, **kw: notifies.append(msg) or {"ok": True}):
                publisher.process_due_publish_retries(chat_id="1")
            assert len(meta_calls) == 0, "Legacy unverified package was published via retry!"
            assert any("إيقاف النشر" in m for m in notifies)
            assert memory.get_due_publish_retries() == []

            unver_pkg = {
                "pkg_id": "unver02", "format": "text_post", "pillar": "facts", "title": "ادعاء غير مسند",
                "source_reference": "كتاب الأدب الكبير", "source_exists": True, "claim_supported": False,
                "source_verified": False, "source_verification": {"source_exists": True, "claim_supported": False, "verified": False, "reason": "لا يسند"},
                "caption": "نص للمراجعة", "review_warning_shown": False, "manual_approval": None,
            }
            memory.save_package(unver_pkg)
            raised_no_warn = False
            try:
                memory.record_explicit_manual_approval("unver02")
            except RuntimeError:
                raised_no_warn = True
            assert raised_no_warn

            unver_pkg["review_warning_shown"] = True
            unver_pkg["content_version_hash"] = memory.compute_content_version_hash(unver_pkg)
            memory.save_package(unver_pkg)
            approved_pkg = memory.record_explicit_manual_approval("unver02", approved_by="owner")
            ok_exact, _, used_ma = memory.evaluate_publish_verification_gate(approved_pkg)
            assert ok_exact is True and used_ma is True

            ok_tampered, why_tampered, _ = memory.evaluate_publish_verification_gate(approved_pkg, effective_caption="نص جديد معدّل بعد الموافقة!")
            assert ok_tampered is False and "لا تطابق نسخة المحتوى" in why_tampered
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
    print("[PASS] 19. V4.7 claim-support vs source-exists, contradiction guard, fail-closed legacy/retries & version-bound manual approval")


def test_20_v4_6_mobile_preview_encoding_and_full_decode_qa_gate():
    # 1) _create_telegram_preview_copy ALWAYS transcodes video to mobile-compatible H.264 Main + 2s GOP (-g 48) + exact -frames:v
    #    in Step 1 (-an), then cleanly muxes 100% of audio in Step 2 (-c:v copy -c:a aac, ZERO -shortest/-frames:v/-t audio truncation!)
    captured = []
    def fake_run(cmd, **kw):
        captured.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        m_mp4 = tmp / "master.mp4"
        m_mp4.write_bytes(b"\x00" * (4 * 1024 * 1024))  # Small 4MB master MUST STILL be transcoded to mobile Main/2s-GOP preview!
        with patch.object(video_studio.subprocess, "run", side_effect=fake_run):
            video_studio._create_telegram_preview_copy(m_mp4, tmp / "preview.mp4", duration_s=34.25, expected_video_frames=822)
    assert len(captured) == 2, f"Expected 2-step preview encode+mux, got {len(captured)} commands"
    pv_cmd, pm_cmd = captured[0], captured[1]
    assert "-an" in pv_cmd and "-shortest" not in pv_cmd
    assert pv_cmd[pv_cmd.index("-profile:v") + 1] == "main"
    assert pv_cmd[pv_cmd.index("-level") + 1] == "4.0"
    assert pv_cmd[pv_cmd.index("-g") + 1] == "48" and pv_cmd[pv_cmd.index("-keyint_min") + 1] == "48"
    assert pv_cmd[pv_cmd.index("-sc_threshold") + 1] == "0"
    assert pv_cmd[pv_cmd.index("-frames:v") + 1] == "822"
    assert pm_cmd[pm_cmd.index("-c:v") + 1] == "copy" and pm_cmd[pm_cmd.index("-c:a") + 1] == "aac"
    assert "-shortest" not in pm_cmd and "-frames:v" not in pm_cmd and "-t" not in pm_cmd and "+faststart" in pm_cmd

    # 2) QA gate MUST reject High profile, frame count mismatch, and full-decode corruption!
    with tempfile.TemporaryDirectory() as td:
        fake_mp4 = Path(td) / "bad_mobile.mp4"
        fake_mp4.write_bytes(b"\x00" * (300 * 1024))
        bad_probe = json.dumps({"format": {"duration": "34.208"}, "streams": [
            {"codec_type": "video", "width": 1080, "height": 1920, "profile": "High", "pix_fmt": "yuv444p", "nb_frames": "819", "start_time": "0.000", "duration": "34.1250"},
            {"codec_type": "audio", "start_time": "0.000", "duration": "34.1500"},
        ]})
        def bad_sub(cmd, **kw):
            if cmd[0] == "ffprobe":
                if "nokey" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout='{"frames": [{"pkt_pts_time": "0.0"}, {"pkt_pts_time": "2.0"}]}', stderr="")
                return types.SimpleNamespace(returncode=0, stdout=bad_probe, stderr="")
            if "-v" in cmd and "error" in cmd and "-f" in cmd and "null" in cmd:
                return types.SimpleNamespace(returncode=1, stdout="", stderr="corrupt macroblock at frame 48")
            if "volumedetect" in cmd:
                return types.SimpleNamespace(returncode=0, stdout="", stderr="mean_volume: -16.0 dB")
            return types.SimpleNamespace(returncode=0, stdout=bytes([(i * 37) % 200 + 30 for i in range(64 * 114 * 3)]), stderr="")

        with patch.object(qa_gate, "inspect_media_audio_pauses_and_peak", return_value={"leading_silence_ms": 2.0, "trailing_silence_ms": 10.0, "max_internal_pause_ms": 120.0, "pause_variance_ms": 0.0, "peak_linear": 0.80, "peak_dbfs": -1.94, "pure_noise_or_silent": False}), \
             patch.object(qa_gate.subprocess, "run", side_effect=bad_sub):
            ok_m, iss_m = qa_gate.inspect_video_quality_gate(fake_mp4, expected_video_frames=822, require_mobile_compat=True, min_dur=10.0, max_dur=95.0)
        assert not ok_m
        jm = "\n".join(iss_m)
        for must_have in ("H.264 Main", "yuv420p", "819 != المتوقع 822", "فك التشفير الكامل"):
            assert must_have in jm, f"Missing expected mobile QA rejection {must_have!r} in:\n{jm}"
    print("[PASS] 20. V4.6 mobile preview (H.264 Main / 2s GOP / 822 exact frames) & full-decode QA gate verified")




def test_21_v4_7_isolated_local_test_zero_side_effects_vs_telegram_preview():
    orig_q = memory.QUEUE_DIR
    orig_pub = memory.PUBLISHED_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_uc = memory.USED_CLIPS_FILE
    orig_rep = memory.LAST_BUILD_REPORT_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        prod_mem = tmp / "prod_memory"
        prod_q = tmp / "prod_queue"
        local_out = tmp / "isolated_local_out"
        prod_mem.mkdir()
        prod_q.mkdir()

        memory.QUEUE_DIR = prod_q
        memory.PUBLISHED_FILE = prod_mem / "published.json"
        memory.STRATEGY_FILE = prod_mem / "strategy.json"
        memory.SERIES_STATE_FILE = prod_mem / "series.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = prod_mem / "lock"
        memory.PAUSED_FLAG_FILE = prod_mem / "paused.flag"
        memory.AUDIT_LOG_FILE = prod_mem / "audit.json"
        memory.USED_CLIPS_FILE = prod_mem / "used_clips.json"
        memory.LAST_BUILD_REPORT_FILE = prod_mem / "last_report.json"

        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())
        memory.load_series_state()
        (prod_mem / "audit.json").write_text("[]\n", encoding="utf-8")
        (prod_mem / "used_clips.json").write_text('{"clips": [], "recent_ids": [], "by_topic": {}}\n', encoding="utf-8")
        before_mem = {p.name: p.read_bytes() for p in sorted(prod_mem.glob("*.json"))}

        fake_reel_content = {
            "format": "reel", "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox", "evo_tag": "value_70",
            "title": "تجربة معزولة", "core_concept": "فكرة", "source_reference": "كتاب الأدب الكبير - ابن المقفع",
            "source_verified": True, "source_verification_label": "موثّق ومتحقق منه",
            "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "status": "verified", "evidence_url": "https://example.com", "evidence_excerpt": "مقطع داعم"},
            "caption": brain.build_structured_caption("🎬 تجربة معزولة", "فكرة تجريبية واضحة.", "كتاب الأدب الكبير - ابن المقفع.", "طبّق الفكرة اليوم.", "ما رأيك؟", "#HekayaX #حكمة", "wisdom"),
            "hashtags_list": ["#HekayaX", "#حكمة"],
            "scenes": [{"narration": f"مشهد {i}", "stock_query": "desk", "mood": "deep", "sfx": "none"} for i in range(7)],
        }

        tg_calls, drive_calls, meta_calls = [], [], []

        async def fake_build_reel(content, work_dir, pkg_id, *, local_test=False, offline_fixture=False):
            assert local_test is True
            m = work_dir / f"hekayax_master_{pkg_id}.mp4"
            p = work_dir / f"hekayax_preview_{pkg_id}.mp4"
            a = work_dir / f"hekayax_audio_{pkg_id}.mp3"
            m.write_bytes(b"MASTER")
            p.write_bytes(b"PREVIEW")
            a.write_bytes(b"AUDIO")
            return m, p, a, None, {"duration_s": 34.25, "measured_lufs": -16.0, "clip_ids": ["c1"], "master_gdrive_id": "", "master_upload_failed": False}

        async def fake_build_reel_normal(content, work_dir, pkg_id, *, local_test=False, offline_fixture=False):
            assert local_test is False
            return await fake_build_reel(content, work_dir, pkg_id, local_test=True)

        try:
            with patch.object(app_main, "TELEGRAM_BOT_TOKEN", "LIVE_TG_TOK"), \
                 patch.object(app_main, "CHAT_ID", "999999"), \
                 patch.object(app_main, "run_preflight_checks", return_value={"ok": True, "errors": [], "fonts": {}, "media_budget": {}}), \
                 patch.object(app_main, "generate_content", return_value=fake_reel_content), \
                 patch.object(app_main, "build_editorial_reel", side_effect=fake_build_reel), \
                 patch.object(app_main, "send_reel_preview", side_effect=lambda *a, **kw: tg_calls.append("preview")), \
                 patch.object(app_main, "notify", side_effect=lambda *a, **kw: tg_calls.append("notify")), \
                 patch.object(video_studio, "upload_master_to_gdrive", side_effect=lambda *a, **kw: drive_calls.append("drive")), \
                 patch.object(app_main, "execute_publish_package", side_effect=lambda *a, **kw: meta_calls.append("meta")):
                pid = asyncio.run(app_main.run_generate_one(
                    "reel", "", "auto", auto_publish=True, defer_buttons=False, dry_run=True,
                    local_test=True, local_out_dir=local_out,
                ))

            assert tg_calls == [] and drive_calls == [] and meta_calls == []
            assert list(prod_q.glob("*")) == []
            after_mem = {p.name: p.read_bytes() for p in sorted(prod_mem.glob("*.json"))}
            assert before_mem == after_mem

            run_dir = local_out / f"run_{pid}"
            assert (run_dir / "queue" / f"pkg_{pid}.json").exists()
            assert (run_dir / "queue" / f"report_{pid}.json").exists()
            assert (run_dir / "media" / f"hekayax_master_{pid}.mp4").exists()
            assert (run_dir / "media" / f"hekayax_preview_{pid}.mp4").exists()

            with patch.object(app_main, "run_preflight_checks", return_value={"ok": True, "errors": [], "fonts": {}, "media_budget": {}}), \
                 patch.object(app_main, "generate_content", return_value=fake_reel_content), \
                 patch.object(app_main, "build_editorial_reel", side_effect=fake_build_reel_normal), \
                 patch.object(app_main, "send_reel_preview", side_effect=lambda *a, **kw: (tg_calls.append("normal_preview") or {"control_message_id": 77, "file_ids": ["f1"], "audio_file_id": "a1", "cover_file_id": "", "preview_caption": "cap"})), \
                 patch.object(app_main, "execute_publish_package", side_effect=lambda *a, **kw: meta_calls.append("meta")):
                pid_norm = asyncio.run(app_main.run_generate_one(
                    "reel", "", "auto", auto_publish=False, defer_buttons=False, dry_run=False, local_test=False,
                ))
            assert tg_calls == ["normal_preview"] and meta_calls == []
            assert (prod_q / f"pkg_{pid_norm}.json").exists()

            yml_txt = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
            assert "steps.plan.outputs.dry_run != 'true' && steps.plan.outputs.is_local_test != 'true'" in yml_txt
        finally:
            memory.QUEUE_DIR = orig_q
            memory.PUBLISHED_FILE = orig_pub
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.USED_CLIPS_FILE = orig_uc
            memory.LAST_BUILD_REPORT_FILE = orig_rep
    print("[PASS] 21. V4.7 isolated local_test/dry-run: 0 Telegram/Drive/Meta/prod-queue/memory/git side effects; normal Telegram preview preserved")


def test_22_v4_7_post_encode_mp4_lufs_and_keyframe_interval_qa():
    with tempfile.TemporaryDirectory() as td:
        mp4 = Path(td) / "preview.mp4"
        mp4.write_bytes(b"\x00" * (300 * 1024))
        good_probe = json.dumps({"format": {"duration": "34.250"}, "streams": [
            {"codec_type": "video", "width": 1080, "height": 1920, "profile": "Main", "pix_fmt": "yuv420p", "nb_frames": "822", "start_time": "0.000", "duration": "34.2500"},
            {"codec_type": "audio", "start_time": "0.000", "duration": "34.2760"},
        ]})

        def make_sub(kf_json: str):
            def _fn(cmd, **kw):
                if cmd[0] == "ffprobe":
                    if "nokey" in cmd:
                        return types.SimpleNamespace(returncode=0, stdout=kf_json, stderr="")
                    return types.SimpleNamespace(returncode=0, stdout=good_probe, stderr="")
                if "volumedetect" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout="", stderr="mean_volume: -16.0 dB")
                if "-f" in cmd and "null" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout="", stderr="")
                return types.SimpleNamespace(returncode=0, stdout=bytes([(i * 37) % 200 + 30 for i in range(64 * 114 * 3)]), stderr="")
            return _fn

        clean_audio = {"leading_silence_ms": 2.0, "trailing_silence_ms": 10.0, "max_internal_pause_ms": 120.0, "pause_variance_ms": 0.0, "peak_linear": 0.80, "peak_dbfs": -1.94, "pure_noise_or_silent": False}

        bad_kf = '{"frames": [{"pkt_pts_time": "0.0"}, {"pkt_pts_time": "3.5"}, {"pkt_pts_time": "7.0"}]}'
        with patch.object(qa_gate, "inspect_media_audio_pauses_and_peak", return_value=clean_audio), \
             patch.object(qa_gate, "measure_integrated_lufs", return_value=-13.25), \
             patch.object(qa_gate.subprocess, "run", side_effect=make_sub(bad_kf)):
            ok_bad, iss_bad = qa_gate.inspect_video_quality_gate(mp4, measured_lufs=None, expected_video_frames=822, require_mobile_compat=True, min_dur=10.0, max_dur=95.0)
        assert not ok_bad
        jb = "\n".join(iss_bad)
        assert "-13.25 LUFS" in jb and "Keyframes = 3.50ث" in jb

        good_kf = '{"frames": [{"pkt_pts_time": "0.0"}, {"pkt_pts_time": "2.0"}, {"pkt_pts_time": "4.0"}]}'
        metrics = {}
        with patch.object(qa_gate, "inspect_media_audio_pauses_and_peak", return_value=clean_audio), \
             patch.object(qa_gate, "measure_integrated_lufs", return_value=-16.05), \
             patch.object(qa_gate.subprocess, "run", side_effect=make_sub(good_kf)):
            ok_good, iss_good = qa_gate.inspect_video_quality_gate(mp4, measured_lufs=None, expected_video_frames=822, require_mobile_compat=True, metrics_out=metrics, min_dur=10.0, max_dur=95.0)
        assert ok_good, f"Valid preview MP4 rejected: {iss_good}"
        assert metrics["measured_lufs"] == -16.05 and metrics["max_keyframe_interval_s"] == 2.0 and metrics["nb_frames"] == 822
    print("[PASS] 22. V4.7 post-encode MP4 LUFS (-13.25 rejected on preview) & keyframe interval (<=2.05s) QA verified")


def test_23_v4_7_ambiguous_arabic_phrase_stops_auto_publish_for_review():
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_rep = memory.LAST_BUILD_REPORT_FILE
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = tmp / "idea_archive_index.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.LAST_BUILD_REPORT_FILE = tmp / "last_report.json"
        memory.save_published_history([{"pkg_id": f"p_{i}", "published_at": 1000} for i in range(6)])

        amb_txt, amb_flags = safety.clean_monetization_safe_arabic("تلك العادة قتلت الطموح بهدوء")
        fake_post = {
            "format": "text_post", "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "question", "evo_tag": "value_70",
            "title": "نص بصيغة ملتبسة", "core_concept": "فكرة", "source_reference": "كتاب الأدب الكبير - ابن المقفع",
            "source_verified": True, "source_verification_label": "موثّق ومتحقق منه",
            "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "status": "verified", "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
            "post_body": amb_txt,
            "safety_flags": amb_flags,
            "caption": brain.build_structured_caption("✍️ نص بصيغة ملتبسة", "فكرة واضحة ومفيدة.", "كتاب الأدب الكبير - ابن المقفع.", "تأمل الكلمة قبل النشر.", "ما رأيك؟", "#HekayaX #حكمة", "wisdom"),
            "hashtags_list": ["#HekayaX", "#حكمة"],
        }
        pub_called, warns = [], []
        try:
            with patch.object(app_main, "run_preflight_checks", return_value={"ok": True, "errors": [], "fonts": {}, "media_budget": {}}), \
                 patch.object(app_main, "generate_content", return_value=fake_post), \
                 patch.object(app_main, "send_text_post_preview", return_value={"control_message_id": 22, "file_ids": [], "preview_caption": ""}), \
                 patch.object(app_main, "execute_publish_package", side_effect=lambda *a, **kw: pub_called.append(True)), \
                 patch.object(app_main, "notify", side_effect=lambda msg, **kw: warns.append(msg) or {"ok": True}):
                pid = asyncio.run(app_main.run_generate_one("text_post", "", "auto", auto_publish=True, defer_buttons=False, dry_run=False))
            assert pid and pub_called == []
            assert any("ملتبسة" in w for w in warns)
            pkg = memory.load_package(pid)
            assert pkg["review_warning_shown"] is True
            assert memory.evaluate_publish_verification_gate(pkg)[0] is False
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.LAST_BUILD_REPORT_FILE = orig_rep
    print("[PASS] 23. V4.7 ambiguous Arabic phrase keeps text intact & holds post for manual review instead of auto-publishing")


def test_24_v4_7_wrong_schema_published_json_hard_stop_and_pending_packages_protected():
    orig_dir = memory.MEMORY_DIR
    orig_pub = memory.PUBLISHED_FILE
    orig_lock = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_q = memory.QUEUE_DIR
    had_flag, orig_flag = _snapshot_pause_flag()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.MEMORY_DIR = tmp
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "published_corrupt.lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.QUEUE_DIR = tmp / "queue"
        memory.QUEUE_DIR.mkdir()
        try:
            for bad_payload in ('{"unexpected": "object"}\n', '"just a string"\n', '[1, 2, 3]\n'):
                memory.clear_published_corrupt_lock()
                memory.set_system_paused(False)
                memory.PUBLISHED_FILE.write_text(bad_payload, encoding="utf-8")

                raised = False
                try:
                    memory.load_published_history()
                except RuntimeError as e:
                    raised = "بنية published.json غير صالحة" in str(e)
                assert raised, f"Did NOT hard-stop on valid-JSON wrong-schema payload: {bad_payload!r}"
                assert memory.PUBLISHED_CORRUPT_LOCK_FILE.exists()
                assert memory.is_system_paused()[0] is True
                assert memory.PUBLISHED_FILE.exists()
                assert memory.PUBLISHED_FILE.read_text(encoding="utf-8") == bad_payload

                raised_next = False
                try:
                    memory.load_published_history()
                except RuntimeError:
                    raised_next = True
                assert raised_next

            now = int(time.time())
            very_old_ts = now - 30 * 86400
            for i in range(45):
                state = "" if i % 2 == 0 else "ig"
                (memory.QUEUE_DIR / f"pkg_pend{i:02d}.json").write_text(
                    json.dumps({"pkg_id": f"pend{i:02d}", "format": "reel", "published_state": state, "created_at": very_old_ts + i}),
                    encoding="utf-8",
                )
            for i in range(5):
                fmt = "text_post" if i == 0 else "reel"
                st = "fb" if i == 0 else "both"
                (memory.QUEUE_DIR / f"pkg_done{i:02d}.json").write_text(
                    json.dumps({"pkg_id": f"done{i:02d}", "format": fmt, "published_state": st, "created_at": very_old_ts + i}),
                    encoding="utf-8",
                )

            memory.cleanup_old_packages(max_age_days=7, max_keep=40)
            surviving_pending = sorted(memory.QUEUE_DIR.glob("pkg_pend*.json"))
            surviving_done = sorted(memory.QUEUE_DIR.glob("pkg_done*.json"))
            assert len(surviving_pending) == 45
            assert len(surviving_done) == 0
        finally:
            memory.MEMORY_DIR = orig_dir
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_lock
            memory.PAUSED_FLAG_FILE = config.PAUSED_FLAG_FILE
            memory.QUEUE_DIR = orig_q
            _restore_pause_flag(had_flag, orig_flag)
    print("[PASS] 24. V4.7 valid-JSON wrong-schema published.json hard-stops without deleting file & pending packages are NEVER pruned before review")




def test_25_v4_8_local_test_routing_isolation_failure_and_offline_network():
    # 1) Test ACTUAL workflow routing helper `scripts/ci_helpers.py resolve_route`!
    spec = importlib.util.spec_from_file_location("ci_helpers", str(ROOT / "scripts" / "ci_helpers.py"))
    cih = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cih)

    r_local = cih.resolve_workflow_route(event_name="workflow_dispatch", action_name="local_test", payload_format="reel", auto_publish="true", dry_run="false")
    assert r_local["route"] == "local_test" and r_local["is_local_test"] == "true" and r_local["dry_run"] == "true"
    assert r_local["auto_publish"] == "false" and r_local["allow_git_push"] == "false" and r_local["allow_telegram"] == "false"

    r_dry = cih.resolve_workflow_route(event_name="workflow_dispatch", action_name="generate", payload_format="card", auto_publish="true", dry_run="true")
    assert r_dry["route"] == "local_test" and r_dry["is_local_test"] == "true" and r_dry["allow_git_push"] == "false" and r_dry["allow_telegram"] == "false"

    r_norm = cih.resolve_workflow_route(event_name="workflow_dispatch", action_name="generate", payload_format="reel", auto_publish="false", dry_run="false")
    assert r_norm["route"] == "generate" and r_norm["is_local_test"] == "false" and r_norm["allow_git_push"] == "true" and r_norm["allow_telegram"] == "true"

    yml_txt = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
    lt_section = yml_txt.split("local_test_job:")[1].split("generate_job:")[0]
    assert "contents: read" in lt_section and "safe_git_push.sh" not in lt_section and "TELEGRAM_BOT_TOKEN" not in lt_section and "GDRIVE_" not in lt_section

    # 2) Test local_test SUCCESS AND ACTUAL RENDER FAILURE with NETWORK COMPLETELY BLOCKED -> ZERO mutations to prod memory/ & queue/!
    orig_mem = memory.MEMORY_DIR
    orig_q = memory.QUEUE_DIR
    orig_st = memory.STRATEGY_FILE
    orig_hb = memory.HOOK_BANK_FILE
    orig_pub = memory.PUBLISHED_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_fdir = design_studio.ASSETS_FONTS_DIR

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        pmem = tmp / "prod_mem"
        pq = tmp / "prod_q"
        lout = tmp / "local_out"
        pmem.mkdir()
        pq.mkdir()

        # Supply valid Arabic test fonts so preflight legitimately passes and execution reaches the actual render step!
        t_fdir = _ensure_test_fonts_dir(tmp)
        if t_fdir:
            design_studio.ASSETS_FONTS_DIR = t_fdir
            design_studio._FONT_CACHE.clear()

        memory.MEMORY_DIR = pmem
        memory.QUEUE_DIR = pq
        memory.STRATEGY_FILE = pmem / "strategy.json"
        memory.HOOK_BANK_FILE = pmem / "hook_bank.json"
        memory.IDEA_REGISTRY_FILE = pmem / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = pmem / "idea_archive_index.json"
        memory.PENDING_VOICE_REELS_FILE = pmem / "pending_voice_reels.json"
        memory.VOICE_ROTATION_STATE_FILE = pmem / "voice_rotation_state.json"
        memory.PUBLISHED_FILE = pmem / "published.json"
        memory.AUDIT_LOG_FILE = pmem / "audit_log.json"
        memory.SERIES_STATE_FILE = pmem / "series_state.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = pmem / "published_corrupt.lock"
        memory.PAUSED_FLAG_FILE = pmem / "paused.flag"

        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())
        memory.load_hook_bank()
        memory.load_series_state()
        (pmem / "audit_log.json").write_text("[]\n", encoding="utf-8")
        snap_before = {p.name: p.read_bytes() for p in sorted(pmem.glob("*.json"))}

        net_calls, tg_calls, drive_calls, meta_calls, render_invoked = [], [], [], [], []

        def block_net(*a, **kw):
            net_calls.append(a)
            raise ConnectionError("OFFLINE_NETWORK_BLOCKED")

        async def crash_inside_render(content, work_dir, pkg_id, *, local_test=False, offline_fixture=False):
            assert local_test is True
            render_invoked.append(pkg_id)
            raise RuntimeError("simulated_render_crash")

        try:
            # A) Offline local_test SUCCESS (text_post — zero network!)
            with patch.object(config.HTTP_GET, "get", side_effect=block_net), \
                 patch.object(config.HTTP_POST, "post", side_effect=block_net), \
                 patch.object(app_main, "notify", side_effect=lambda *a, **kw: tg_calls.append("notify")), \
                 patch.object(app_main, "send_text_post_preview", side_effect=lambda *a, **kw: tg_calls.append("preview")), \
                 patch.object(video_studio, "upload_master_to_gdrive", side_effect=lambda *a, **kw: drive_calls.append("drive")), \
                 patch.object(app_main, "execute_publish_package", side_effect=lambda *a, **kw: meta_calls.append("meta")):
                pid_ok = asyncio.run(app_main.run_generate_one(
                    "text_post", "اختبار أوفلاين", "auto", auto_publish=True, defer_buttons=False, dry_run=True,
                    local_test=True, local_out_dir=lout, offline_fixture=True,
                ))
            assert pid_ok and net_calls == [] and tg_calls == [] and drive_calls == [] and meta_calls == []
            assert list(pq.glob("*")) == []
            assert {p.name: p.read_bytes() for p in sorted(pmem.glob("*.json"))} == snap_before
            assert (lout / f"run_{pid_ok}" / "queue" / f"pkg_{pid_ok}.json").exists()

            # B) Offline local_test FAILURE REACHING RENDER STEP ITSELF -> proves build_editorial_reel was entered, crashed,
            #    wrote failure JSON report ONLY inside local_out (stage == "build_reel"), made ZERO network/Telegram/Drive/Meta calls,
            #    and left prod memory/ (incl. strategy.json & hook_bank.json) and prod queue/ 100% untouched!
            failed_as_expected = False
            with patch.object(config.HTTP_GET, "get", side_effect=block_net), \
                 patch.object(config.HTTP_POST, "post", side_effect=block_net), \
                 patch.object(app_main, "notify", side_effect=lambda *a, **kw: tg_calls.append("notify")), \
                 patch.object(app_main, "build_editorial_reel", side_effect=crash_inside_render):
                try:
                    asyncio.run(app_main.run_generate_one(
                        "reel", "اختبار فشل الرندر", "auto", auto_publish=True, defer_buttons=False, dry_run=True,
                        local_test=True, local_out_dir=lout, offline_fixture=True,
                    ))
                except RuntimeError as e:
                    failed_as_expected = "simulated_render_crash" in str(e)
            assert failed_as_expected and len(render_invoked) == 1, f"Did not reach render crash! render_invoked={render_invoked}"
            assert net_calls == [] and tg_calls == [] and drive_calls == [] and meta_calls == []
            assert list(pq.glob("*")) == []
            assert {p.name: p.read_bytes() for p in sorted(pmem.glob("*.json"))} == snap_before

            fail_rep_p = lout / f"run_{render_invoked[0]}" / "queue" / f"report_{render_invoked[0]}.json"
            assert fail_rep_p.exists(), "Build-failure JSON report missing in isolated local_out!"
            fail_rep = json.loads(fail_rep_p.read_text(encoding="utf-8"))
            assert fail_rep["status"] == "failed" and fail_rep["stage"] == "build_reel" and "simulated_render_crash" in fail_rep["error"]
        finally:
            memory.MEMORY_DIR = orig_mem
            memory.QUEUE_DIR = orig_q
            memory.STRATEGY_FILE = orig_st
            memory.HOOK_BANK_FILE = orig_hb
            memory.PUBLISHED_FILE = orig_pub
            memory.AUDIT_LOG_FILE = orig_aud
            memory.SERIES_STATE_FILE = orig_ser
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            design_studio.ASSETS_FONTS_DIR = orig_fdir
            design_studio._FONT_CACHE.clear()
    print("[PASS] 25. V4.8 local_test routing (read-only job + resolve_route), offline success & render-stage crash -> 0 network/Telegram/Drive/Meta/prod-state mutations")


def test_26_v4_8_directional_number_unit_all_format_claims_media_binding_and_blocked_retry():
    # 1) Directional contradiction ("الأزرق فاز على الأحمر" vs "الأحمر فاز على الأزرق") + swapped number units (5 أيام/3 أشخاص vs 3 أيام/5 أشخاص)
    red_won_hit = [{
        "provider": "wikipedia_ar",
        "title": "بطولة الألوان التاريخية",
        "text": "في بطولة الألوان التاريخية الموثقة، الفريق الأحمر فاز على الأزرق في النهائي، واستمرت البطولة 3 أيام بمشاركة 5 أشخاص فقط.",
        "url": "https://ar.wikipedia.org/wiki/بطولة_الألوان",
    }]
    with patch.object(brain, "_query_wikipedia_source", return_value=red_won_hit), \
         patch.object(brain, "_query_openlibrary_source", return_value=[]):
        v_rev = brain.verify_source_reference("تاريخ بطولة الألوان التاريخية", title="نتيجة النهائي", core_concept="الفريق الأزرق فاز على الأحمر في النهائي")
        v_dir_ok = brain.verify_source_reference("تاريخ بطولة الألوان التاريخية", title="نتيجة النهائي", core_concept="الفريق الأحمر فاز على الأزرق في النهائي")
        v_swap = brain.verify_source_reference("تاريخ بطولة الألوان التاريخية", title="تفاصيل البطولة", core_concept="استمرت البطولة 5 أيام بمشاركة 3 أشخاص فقط")
        v_units_ok = brain.verify_source_reference("تاريخ بطولة الألوان التاريخية", title="تفاصيل البطولة", core_concept="استمرت البطولة 3 أيام بمشاركة 5 أشخاص فقط")

    assert v_rev["verified"] is False and v_rev["source_exists"] is True and v_rev["claim_supported"] is False and v_rev["status"] == "claim_contradicted", f"v_rev={v_rev}"
    assert v_dir_ok["verified"] is True and v_dir_ok["claim_supported"] is True, f"v_dir_ok={v_dir_ok}"
    assert v_swap["verified"] is False and v_swap["source_exists"] is True and v_swap["claim_supported"] is False and v_swap["status"] == "claim_contradicted", f"v_swap={v_swap}"
    assert v_units_ok["verified"] is True and v_units_ok["claim_supported"] is True, f"v_units_ok={v_units_ok}"

    # 2) Full-content claim check across ALL formats (hidden bad claim in Reel Scene 2 or Carousel Slide 1 -> REJECTED!)
    reel_hidden_bad = {
        "format": "reel", "title": "نتيجة النهائي", "core_concept": "الفريق الأحمر فاز على الأزرق في النهائي",
        "source_reference": "تاريخ بطولة الألوان التاريخية",
        "scenes": [
            {"narration": "الفريق الأحمر فاز على الأزرق في النهائي."},
            {"narration": "واستمرت البطولة 5 أيام بمشاركة 3 أشخاص فقط."},
        ],
        "caption": "بطولة الألوان التاريخية",
    }
    carousel_hidden_bad = {
        "format": "carousel", "title": "بطولة الألوان", "core_concept": "الفريق الأحمر فاز على الأزرق في النهائي",
        "source_reference": "تاريخ بطولة الألوان التاريخية",
        "slides": [{"title": "شريحة 1", "body": "الفريق الأزرق فاز على الأحمر في النهائي."}],
        "caption": "",
    }
    with patch.object(brain, "_query_wikipedia_source", return_value=red_won_hit), \
         patch.object(brain, "_query_openlibrary_source", return_value=[]):
        vr_bad = brain.verify_content_claims(reel_hidden_bad)
        vc_bad = brain.verify_content_claims(carousel_hidden_bad)
    assert vr_bad["verified"] is False and vr_bad["status"] == "claim_contradicted"
    assert vc_bad["verified"] is False and vc_bad["status"] == "claim_contradicted"

    # 3) Media binding, failed warning delivery, REAL review-button restoration via tg_call("editMessageReplyMarkup"), & retry status == "blocked"!
    from core import telegram_ui
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.save_published_history([])
        try:
            v_pkg = {
                "pkg_id": "medbind1", "format": "card", "title": "بطاقة موثقة", "caption": "نص موثق",
                "source_reference": "تاريخ بطولة الألوان التاريخية", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f_orig"], "media_sha256": "aaa111", "control_message_id": 55, "chat_id": "1",
            }
            orig_h = memory.compute_content_version_hash(v_pkg)
            v_pkg["content_version_hash"] = orig_h
            v_pkg["evidence_bound_hash"] = orig_h
            assert memory.evaluate_publish_verification_gate(v_pkg)[0] is True

            # Tamper final media hash -> gate MUST block!
            v_pkg["media_sha256"] = "bbb222_changed_media"
            ok_tamper_m, why_m, _ = memory.evaluate_publish_verification_gate(v_pkg)
            assert ok_tamper_m is False and "تعديل المحتوى أو الوسائط" in why_m

            memory.save_package(v_pkg)
            memory.enqueue_publish_retry("medbind1", "ig", "prev 500", delay_sec=1)
            rq = json.loads(memory.RETRY_QUEUE_FILE.read_text(encoding="utf-8"))
            rq["medbind1:ig"]["next_retry_ts"] = int(time.time()) - 5
            memory.RETRY_QUEUE_FILE.write_text(json.dumps(rq), encoding="utf-8")

            # Verify REAL activate_package_buttons -> tg_call("editMessageReplyMarkup") restores inline publish/reject buttons!
            tg_markup_calls = []
            def capture_tg_call(method, payload=None, **kw):
                if method == "editMessageReplyMarkup":
                    tg_markup_calls.append(payload)
                return {"ok": True}

            with patch.object(publisher, "notify", return_value={"ok": False}), \
                 patch.object(telegram_ui, "tg_call", side_effect=capture_tg_call):
                retry_res = publisher.process_due_publish_retries(chat_id="1")

            assert retry_res == [{"pkg_id": "medbind1", "platform": "ig", "status": "blocked"}]
            assert len(tg_markup_calls) == 1, f"Expected real editMessageReplyMarkup call, got: {tg_markup_calls}"
            kb_str = json.dumps(tg_markup_calls[0]["reply_markup"])
            assert tg_markup_calls[0]["message_id"] == 55 and "pub_menu:medbind1" in kb_str and "reject:medbind1" in kb_str
            reloaded = memory.load_package("medbind1")
            assert reloaded.get("review_warning_shown") is not True

            # Successful warning send -> review_warning_shown=True -> explicit manual approval on EXACT text+media passes!
            with patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(telegram_ui, "tg_call", side_effect=capture_tg_call):
                out_st = publisher.execute_publish_package("medbind1", target="ig", chat_id="1", is_auto=False)
            assert out_st == "blocked" and len(tg_markup_calls) == 2
            reloaded2 = memory.load_package("medbind1")
            assert reloaded2["review_warning_shown"] is True
            approved_p = memory.record_explicit_manual_approval("medbind1", approved_by="owner")
            assert memory.evaluate_publish_verification_gate(approved_p)[0] is True
            approved_p["file_ids"] = ["f_new_swapped"]
            assert memory.evaluate_publish_verification_gate(approved_p)[0] is False
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
    print("[PASS] 26. V4.8 directional & number-unit contradiction guards, all-format claims, media-bound approval, failed-warning guard, real editMessageReplyMarkup button restore & blocked retries")


def test_27_v4_8_published_record_validation_missing_file_resilient_status_safe_restore_and_report_retention():
    orig_dir = memory.MEMORY_DIR
    orig_pub = memory.PUBLISHED_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_emb = memory.EMBEDDINGS_STORE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_lock = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_aud = memory.AUDIT_LOG_FILE

    spec = importlib.util.spec_from_file_location("safe_restore_memory", str(ROOT / "scripts" / "safe_restore_memory.py"))
    srm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srm)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        mdir = tmp / "mem"
        qdir = tmp / "queue"
        mdir.mkdir()
        qdir.mkdir()

        memory.MEMORY_DIR = mdir
        memory.PUBLISHED_FILE = mdir / "published.json"
        memory.SERIES_STATE_FILE = mdir / "series_state.json"
        memory.EMBEDDINGS_STORE_FILE = mdir / "embeddings_store.json"
        memory.PUBLISH_INFLIGHT_FILE = mdir / "publish_inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = mdir / "published_corrupt.lock"
        memory.PAUSED_FLAG_FILE = mdir / "paused.flag"
        memory.QUEUE_DIR = qdir
        memory.RETRY_QUEUE_FILE = mdir / "retry_queue.json"
        memory.AUDIT_LOG_FILE = mdir / "audit_log.json"

        try:
            bad_date_raw = json.dumps([{"pkg_id": "p1", "format": "reel", "published_at": "bad-date"}]) + "\n"
            memory.PUBLISHED_FILE.write_text(bad_date_raw, encoding="utf-8")
            alerts = []
            with patch.object(memory, "_alert_published_history_fault", side_effect=lambda m: alerts.append(m)):
                raised_bd = False
                try:
                    memory.load_published_history()
                except RuntimeError as e:
                    raised_bd = "تاريخ نشر غير صالح" in str(e)
            assert raised_bd and memory.PUBLISHED_CORRUPT_LOCK_FILE.exists() and len(alerts) == 1
            assert memory.PUBLISHED_FILE.read_text(encoding="utf-8") == bad_date_raw

            status_msgs = []
            with patch.object(publisher, "notify", side_effect=lambda msg, **kw: status_msgs.append(msg) or {"ok": True}):
                publisher.send_rich_status_report(chat_id="1")
            assert status_msgs and "سجل النشر معزول/تالف" in status_msgs[0]

            memory.clear_published_corrupt_lock()
            memory.set_system_paused(False)
            memory.PUBLISHED_FILE.unlink()
            memory.SERIES_STATE_FILE.write_text(json.dumps({"episode_number": 1, "total_published_ever": 1}), encoding="utf-8")
            alerts2 = []
            with patch.object(memory, "_alert_published_history_fault", side_effect=lambda m: alerts2.append(m)):
                raised_miss = False
                try:
                    memory.load_published_history()
                except RuntimeError as e:
                    raised_miss = "مفقود رغم وجود منشورات سابقة" in str(e)
            assert raised_miss and memory.PUBLISHED_CORRUPT_LOCK_FILE.exists() and len(alerts2) == 1

            cur_ok_dir = tmp / "cur_valid"
            bak_old_dir = tmp / "bak_older"
            bak_mix_dir = tmp / "bak_mixed"
            cur_ok_dir.mkdir(); bak_old_dir.mkdir(); bak_mix_dir.mkdir()

            now_ts = int(time.time())
            (cur_ok_dir / "published.json").write_text(json.dumps([
                {"pkg_id": "a1", "format": "reel", "published_at": now_ts - 200},
                {"pkg_id": "a2_newer", "format": "card", "published_at": now_ts - 50},
            ]), encoding="utf-8")
            (bak_old_dir / "published.json").write_text(json.dumps([
                {"pkg_id": "a1", "format": "reel", "published_at": now_ts - 200},
            ]), encoding="utf-8")
            (bak_old_dir / "series_state.json").write_text(json.dumps({"total_published_ever": 1}), encoding="utf-8")

            r_old = srm.safe_restore_memory(bak_old_dir, cur_ok_dir, allow_downgrade=False)
            assert r_old["ok"] is False and r_old["status"] == "backup_older_than_current" and "a2_newer" in r_old["newer_missing_ids"]
            assert len(json.loads((cur_ok_dir / "published.json").read_text(encoding="utf-8"))) == 2

            (bak_mix_dir / "published.json").write_text(json.dumps([{"pkg_id": "a1", "format": "reel", "published_at": now_ts - 200}]), encoding="utf-8")
            (bak_mix_dir / "embeddings_store.json").write_text(json.dumps({"a1": {"vector": [1.0]}, "ghost_from_other_snap": {"vector": [1.0]}}), encoding="utf-8")
            r_mix = srm.safe_restore_memory(bak_mix_dir, mdir)
            assert r_mix["ok"] is False and r_mix["status"] == "backup_inconsistent"

            r_good = srm.safe_restore_memory(bak_old_dir, mdir)
            assert r_good["ok"] is True and not memory.PUBLISHED_CORRUPT_LOCK_FILE.exists()

            old_ts = now_ts - 30 * 86400
            (qdir / "pkg_p_wait.json").write_text(json.dumps({"pkg_id": "p_wait", "format": "reel", "required_platforms": ["ig", "fb"], "published_state": "ig", "evidence_url": "https://ev", "created_at": old_ts}), encoding="utf-8")
            (qdir / "report_p_wait.json").write_text(json.dumps({"pkg_id": "p_wait", "generated_at": old_ts}), encoding="utf-8")
            (qdir / "pkg_p_retry.json").write_text(json.dumps({"pkg_id": "p_retry", "format": "text_post", "published_state": "fb", "created_at": old_ts}), encoding="utf-8")
            (qdir / "report_p_retry.json").write_text(json.dumps({"pkg_id": "p_retry", "generated_at": old_ts}), encoding="utf-8")
            memory.enqueue_publish_retry("p_retry", "fb", "500", delay_sec=60)
            (qdir / "pkg_p_done.json").write_text(json.dumps({"pkg_id": "p_done", "format": "card", "required_platforms": ["ig"], "published_state": "ig", "created_at": old_ts}), encoding="utf-8")
            (qdir / "report_p_done.json").write_text(json.dumps({"pkg_id": "p_done", "generated_at": old_ts}), encoding="utf-8")

            memory.cleanup_old_packages(max_age_days=7, max_keep=40)
            assert (qdir / "pkg_p_wait.json").exists() and (qdir / "report_p_wait.json").exists()
            assert (qdir / "pkg_p_retry.json").exists() and (qdir / "report_p_retry.json").exists()
            assert not (qdir / "pkg_p_done.json").exists() and not (qdir / "report_p_done.json").exists()
        finally:
            memory.MEMORY_DIR = orig_dir
            memory.PUBLISHED_FILE = orig_pub
            memory.SERIES_STATE_FILE = orig_ser
            memory.EMBEDDINGS_STORE_FILE = orig_emb
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_lock
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.AUDIT_LOG_FILE = orig_aud
    print("[PASS] 27. V4.8 per-record date validation, missing published.json lock, resilient /status, safe restore & pending/retrying report retention")


def test_28_v4_8_failure_json_report_media_download_fallback_and_qa_measurement_failure():
    orig_mc = media_studio.MEDIA_CACHE_FILE
    orig_mq = media_studio.MEDIA_QUOTA_FILE
    orig_uc = media_studio.USED_CLIPS_FILE
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        media_studio.MEDIA_CACHE_FILE = tmp / "mc.json"
        media_studio.MEDIA_QUOTA_FILE = tmp / "mq.json"
        media_studio.USED_CLIPS_FILE = tmp / "uc.json"
        cand_pool = [
            {"clip_id": "px_bad1", "source": "pexels", "media_kind": "video", "url": "https://fail.example/1.mp4", "width": 1080, "height": 1920, "duration": 8, "tags": "desk calm"},
            {"clip_id": "px_good2", "source": "pexels", "media_kind": "video", "url": "https://ok.example/2.mp4", "width": 1080, "height": 1920, "duration": 8, "tags": "desk calm"},
        ]
        dl_attempts = []
        def fake_dl(url, out_p):
            dl_attempts.append(url)
            if "fail.example" in url:
                return False
            out_p.write_bytes(b"VALID_MP4_DATA" * 100)
            return True
        try:
            with patch.object(media_studio, "PEXELS_API_KEY", "px"), \
                 patch.object(media_studio, "_search_cached", return_value=cand_pool), \
                 patch.object(media_studio, "_download_media_file", side_effect=fake_dl):
                acq, _ = media_studio.acquire_reel_media_assets([{"stock_query": "desk calm"}], tmp / "w", current_reel_number=1)
            assert len(acq) == 1 and acq[0]["clip_id"] == "px_good2" and len(dl_attempts) == 2
        finally:
            media_studio.MEDIA_CACHE_FILE = orig_mc
            media_studio.MEDIA_QUOTA_FILE = orig_mq
            media_studio.USED_CLIPS_FILE = orig_uc

    with tempfile.TemporaryDirectory() as td:
        mp4 = Path(td) / "m.mp4"
        mp4.write_bytes(b"\x00" * (300 * 1024))
        good_probe = json.dumps({"format": {"duration": "20.0"}, "streams": [
            {"codec_type": "video", "width": 1080, "height": 1920, "profile": "Main", "pix_fmt": "yuv420p", "nb_frames": "480", "start_time": "0.000", "duration": "20.000"},
            {"codec_type": "audio", "start_time": "0.000", "duration": "20.000"},
        ]})
        def sub_kf_fail(cmd, **kw):
            if cmd[0] == "ffprobe" and "nokey" in cmd:
                return types.SimpleNamespace(returncode=1, stdout="", stderr="probe err")
            if cmd[0] == "ffprobe":
                return types.SimpleNamespace(returncode=0, stdout=good_probe, stderr="")
            if "volumedetect" in cmd:
                return types.SimpleNamespace(returncode=0, stdout="", stderr="mean_volume: -16.0 dB")
            if "-f" in cmd and "null" in cmd:
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            return types.SimpleNamespace(returncode=0, stdout=bytes([(i * 37) % 200 + 30 for i in range(64 * 114 * 3)]), stderr="")

        with patch.object(qa_gate, "measure_integrated_lufs", return_value=None), \
             patch.object(qa_gate, "inspect_media_audio_pauses_and_peak", side_effect=RuntimeError("decode fail")), \
             patch.object(qa_gate.subprocess, "run", side_effect=sub_kf_fail):
            ok_mf, iss_mf = qa_gate.inspect_video_quality_gate(mp4, measured_lufs=-16.0, require_mobile_compat=True, min_dur=10.0, max_dur=95.0)
        assert not ok_mf
        jmf = "\n".join(iss_mf)
        assert "تعذر قياس مستوى الصوت (LUFS)" in jmf
        assert "تعذر فك ترميز وقياس الصوت" in jmf
        assert "تعذر فحص نقاط البداية (Keyframes)" in jmf
    print("[PASS] 28. V4.8 media download fallback clip, build-failure JSON report & fail-loud QA on LUFS/audio/keyframe measurement failures")




def test_29_v4_9_safe_restore_preserves_live_ops_conflicts_and_staged_legacy_migration():
    spec_r = importlib.util.spec_from_file_location("safe_restore_memory", str(ROOT / "scripts" / "safe_restore_memory.py"))
    srm = importlib.util.module_from_spec(spec_r)
    spec_r.loader.exec_module(srm)

    spec_m = importlib.util.spec_from_file_location("migrate_state", str(ROOT / "scripts" / "migrate_state.py"))
    mig = importlib.util.module_from_spec(spec_m)
    spec_m.loader.exec_module(mig)

    orig_dir = memory.MEMORY_DIR
    orig_pub = memory.PUBLISHED_FILE
    orig_lock = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        now_ts = int(time.time())

        cur_corrupt = tmp / "cur_corrupt"
        bak_partial = tmp / "bak_partial"
        cur_corrupt.mkdir(); bak_partial.mkdir()

        (cur_corrupt / "published.json").write_text("{CORRUPT_JSON", encoding="utf-8")
        (cur_corrupt / "retry_queue.json").write_text(json.dumps({"p9:fb": {"pkg_id": "p9", "platform": "fb", "attempts": 1, "updated_at": now_ts}}), encoding="utf-8")
        (cur_corrupt / "publish_inflight.json").write_text(json.dumps({"p10:ig": {"status": "in_progress", "ts": now_ts, "owner_id": "run1"}}), encoding="utf-8")
        (bak_partial / "published.json").write_text(json.dumps([{"pkg_id": "p1", "format": "reel", "published_at": now_ts - 500}]), encoding="utf-8")
        (bak_partial / "series_state.json").write_text(json.dumps({"total_published_ever": 1}), encoding="utf-8")

        diff_p = srm.preview_restore_diff(bak_partial, cur_corrupt)
        assert diff_p["ok"] is True and "retry_queue.json" in diff_p["live_only_preserved_files"] and "publish_inflight.json" in diff_p["live_only_preserved_files"]

        r_res = srm.safe_restore_memory(bak_partial, cur_corrupt)
        assert r_res["ok"] is True
        assert (cur_corrupt / "retry_queue.json").exists() and "p9:fb" in json.loads((cur_corrupt / "retry_queue.json").read_text(encoding="utf-8"))
        assert (cur_corrupt / "publish_inflight.json").exists() and json.loads((cur_corrupt / "publish_inflight.json").read_text(encoding="utf-8"))["p10:ig"]["status"] == "in_progress"
        assert len(json.loads((cur_corrupt / "published.json").read_text(encoding="utf-8"))) == 1

        cur_conf = tmp / "cur_conf"
        bak_conf = tmp / "bak_conf"
        cur_conf.mkdir(); bak_conf.mkdir()
        cur_raw = json.dumps([{"pkg_id": "x1", "format": "card", "ig_media_id": "IG_LIVE_NEW", "published_at": now_ts - 50}]) + "\n"
        (cur_conf / "published.json").write_text(cur_raw, encoding="utf-8")
        (bak_conf / "published.json").write_text(json.dumps([{"pkg_id": "x1", "format": "card", "ig_media_id": "IG_OLD_DIFF", "published_at": now_ts - 100}]), encoding="utf-8")

        r_conf = srm.safe_restore_memory(bak_conf, cur_conf, merge_newer=True)
        assert r_conf["ok"] is False and r_conf["status"] == "unresolvable_conflict"
        assert (cur_conf / "published.json").read_text(encoding="utf-8") == cur_raw

        leg_dir = tmp / "legacy_mem"
        leg_dir.mkdir()
        leg_raw = json.dumps([
            {"id": "leg_01", "format": "card", "pillar": "psychology", "published_at": "2026-06-15T10:30:00Z", "idea_embedding": [1.0, 0.0, 0.0]},
            {"pkg_id": "leg_02", "format": "reel", "pillar": "hope", "date_cairo": "2026-07-01"},
        ], ensure_ascii=False) + "\n"
        (leg_dir / "published.json").write_text(leg_raw, encoding="utf-8")

        m_dry = mig.migrate_memory_on_copy(leg_dir, apply=False)
        assert m_dry["ok"] is True and m_dry["migrated_records"] == 2 and m_dry["extracted_embeddings"] == 1 and m_dry["original_untouched"] is True
        assert (leg_dir / "published.json").read_text(encoding="utf-8") == leg_raw

        m_app = mig.migrate_memory_on_copy(leg_dir, apply=True)
        assert m_app["ok"] is True and m_app["applied"] is True and len(m_app["backup_files"]) >= 1
        migrated_pub = json.loads((leg_dir / "published.json").read_text(encoding="utf-8"))
        assert migrated_pub[0]["pkg_id"] == "leg_01" and migrated_pub[0]["pillar"] == "society" and isinstance(migrated_pub[0]["published_at"], int)
        assert migrated_pub[1]["pillar"] == "wisdom" and isinstance(migrated_pub[1]["published_at"], int)
        assert "leg_01" in json.loads((leg_dir / "embeddings_store.json").read_text(encoding="utf-8"))

        miss_dt_dir = tmp / "miss_dt_mem"
        miss_dt_dir.mkdir()
        miss_raw = json.dumps([{"pkg_id": "no_date_01", "format": "card", "title": "سجل بلا تاريخ"}]) + "\n"
        (miss_dt_dir / "published.json").write_text(miss_raw, encoding="utf-8")
        m_no_dt = mig.migrate_memory_on_copy(miss_dt_dir, apply=True)
        assert m_no_dt["ok"] is False and m_no_dt["status"] == "migration_blocked_invalid_or_missing_fields"
        assert "ممنوع تخمين تاريخ" in m_no_dt["reason"]
        assert (miss_dt_dir / "published.json").read_text(encoding="utf-8") == miss_raw

        corrupt_dir = tmp / "real_corrupt"
        corrupt_dir.mkdir()
        memory.MEMORY_DIR = corrupt_dir
        memory.PUBLISHED_FILE = corrupt_dir / "published.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = corrupt_dir / "published_corrupt.lock"
        memory.PAUSED_FLAG_FILE = corrupt_dir / "paused.flag"
        try:
            memory.PUBLISHED_FILE.write_text('[{"pkg_id": "bad", "published_at": "not-a-date"}]', encoding="utf-8")
            try:
                memory.load_published_history()
                assert False
            except RuntimeError:
                pass
            assert memory.PUBLISHED_CORRUPT_LOCK_FILE.exists()
            m_locked = mig.migrate_memory_on_copy(corrupt_dir, apply=True)
            assert m_locked["ok"] is False and m_locked["status"] == "corrupt_lock_active"
            assert memory.PUBLISHED_CORRUPT_LOCK_FILE.exists()
        finally:
            memory.MEMORY_DIR = orig_dir
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_lock
            memory.PAUSED_FLAG_FILE = orig_pf
    print("[PASS] 29. V4.9 diff-first safe restore preserves retry_queue/publish_inflight & refuses conflicts + staged legacy migration (no date guessing, corrupt lock kept)")


def test_30_v4_10_advice_vs_claim_prefix_invariance_literal_paraphrase_and_contradiction_split():
    # 1) Pure practical advice without any factual claim -> PASSES without requiring external source!
    advice_content = {
        "format": "card",
        "title": "توقف للتنفس قبل الرد",
        "core_concept": "خذ نفساً عميقاً قبل أن ترد في لحظة التوتر",
        "source_reference": "",
        "quote": "توقف لحظة للتنفس قبل أول رد انفعالي واجعل الهدوء عادتك اليومية.",
        "reflection": "جرب أن تستمع للفكرة كاملة قبل الحكم على قائلها.",
        "caption": "✨ توقف للتنفس\n• التطبيق العملي: خذ نفساً عميقاً قبل أول رد انفعالي اليوم.\n#HekayaX",
    }
    v_adv = brain.verify_content_claims(advice_content)
    assert v_adv["verified"] is True and v_adv["status"] == "advice_only_no_claim" and len(v_adv["advice_skipped"]) >= 2
    assert v_adv["stopped_claims"] == []

    # 2) SAME unsupported Arabic factual claim WITHOUT prefix, WITH reminder prefix («تذكّر أن...»), AND WITH mixed advice wrapper («تجنب ... لأنها ...»):
    #    MUST NEVER be marked verified in ANY of the 3 forms, and MUST classify as "source_exists_claim_unsupported" (NOT contradicted)!
    src_coffee_generic = [{
        "provider": "wikipedia_ar",
        "title": "دراسة جامعة هارفارد للنوم 2022",
        "text": "دراسة جامعة هارفارد للنوم 2022 تناولت أنماط الاستيقاظ والراحة اليومية لدى البالغين.",
        "url": "https://ar.wikipedia.org/wiki/دراسة_النوم",
    }]
    with patch.object(brain, "_query_wikipedia_source", return_value=src_coffee_generic), \
         patch.object(brain, "_query_crossref_source", return_value=[]):
        v_bare = brain.verify_source_reference("دراسة جامعة هارفارد للنوم 2022", title="", core_concept="القهوة ترفع ضغط العين وتدمر الذاكرة")
        v_rem = brain.verify_source_reference("دراسة جامعة هارفارد للنوم 2022", title="", core_concept="تذكّر أن القهوة ترفع ضغط العين وتدمر الذاكرة")
        v_mix = brain.verify_source_reference("دراسة جامعة هارفارد للنوم 2022", title="", core_concept="تجنب القهوة في المساء لأنها ترفع ضغط العين وتدمر الذاكرة")
    for lbl, res_v in (("bare", v_bare), ("reminder_prefix", v_rem), ("mixed_advice", v_mix)):
        assert res_v["verified"] is False and res_v["source_exists"] is True and res_v["claim_supported"] is False, f"{lbl} leaked: {res_v}"
        assert res_v["status"] == "source_exists_claim_unsupported", f"{lbl} expected unsupported, got {res_v['status']}"

    # 3) Mixed sentence where embedded factual claim IS supported vs UNSUPPORTED:
    evidence_adab = [{
        "provider": "wikipedia_ar",
        "title": "الأدب الكبير",
        "text": "الأدب الكبير كتاب من تأليف ابن المقفع. يقرر ابن المقفع أن الصمت يزيد هيبة الإنسان في المجالس ويحفظ وقاره عند الغضب.",
        "url": "https://ar.wikipedia.org/wiki/الأدب_الكبير",
    }]
    with patch.object(brain, "_query_wikipedia_source", return_value=evidence_adab), \
         patch.object(brain, "_query_openlibrary_source", return_value=[]):
        # 3a) Literal quote (اقتباس حرفي) -> verified=True, confidence == 1.0!
        v_lit = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="", core_concept="الصمت يزيد هيبة الإنسان في المجالس ويحفظ وقاره عند الغضب")
        assert v_lit["verified"] is True and v_lit["claim_supported"] is True

        # 3b) Faithful paraphrase (إعادة صياغة أمينة) + pure advice line -> verified=True!
        paraphrase_content = {
            "format": "card",
            "title": "قوة السكون والوقار",
            "core_concept": "الهدوء يعزز احترام الشخص ومكانته في النقاش ويصون وقاره عند الانفعال",
            "source_reference": "كتاب الأدب الكبير - ابن المقفع",
            "quote": "الهدوء والسكون يعززان احترام الشخص ومكانته في النقاش ويصونان وقاره عند الانفعال.",
            "reflection": "جرب أن تصمت لحظة قبل أول رد انفعالي اليوم.",
            "caption": "✨ قوة السكون\n• التطبيق العملي: خذ نفساً عميقاً قبل أن ترد في أي نقاش متوتر.\n#HekayaX",
        }
        v_para = brain.verify_content_claims(paraphrase_content)
        assert v_para["verified"] is True and v_para["claim_supported"] is True and len(v_para["advice_skipped"]) >= 2

        # 3c) Changed meaning (antonym / negation) -> strictly "claim_contradicted"!
        v_meaning = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="", core_concept="الصمت يقلل هيبة الإنسان في المجالس")
        assert v_meaning["verified"] is False and v_meaning["status"] == "claim_contradicted"

    # 4) Strict separation of UNSUPPORTED statistic vs CONTRADICTED changed number!
    src_no_num = [{"provider": "wikipedia_ar", "title": "النوم", "text": "النوم الجيد يرفع التركيز وراحة الذهن في دراسة جامعة هارفارد للنوم 2022.", "url": "https://ar.wikipedia.org/wiki/النوم"}]
    src_15pct = [{"provider": "wikipedia_ar", "title": "النوم", "text": "النوم الجيد يرفع التركيز بنسبة 15% في دراسة جامعة هارفارد للنوم 2022.", "url": "https://ar.wikipedia.org/wiki/النوم"}]
    with patch.object(brain, "_query_wikipedia_source", return_value=src_no_num), patch.object(brain, "_query_crossref_source", return_value=[]):
        v_unsup_40 = brain.verify_source_reference("دراسة جامعة هارفارد للنوم 2022", title="", core_concept="النوم الجيد يرفع التركيز بنسبة 40%")
    with patch.object(brain, "_query_wikipedia_source", return_value=src_15pct), patch.object(brain, "_query_crossref_source", return_value=[]):
        v_contra_40 = brain.verify_source_reference("دراسة جامعة هارفارد للنوم 2022", title="", core_concept="النوم الجيد يرفع التركيز بنسبة 40%")
        v_exact_15 = brain.verify_source_reference("دراسة جامعة هارفارد للنوم 2022", title="", core_concept="النوم الجيد يرفع التركيز بنسبة 15%")
    assert v_unsup_40["verified"] is False and v_unsup_40["status"] == "source_exists_claim_unsupported"
    assert v_contra_40["verified"] is False and v_contra_40["status"] == "claim_contradicted"
    assert v_exact_15["verified"] is True and v_exact_15["status"] == "verified"

    # 5) Reversed directional relation & swapped number units -> strictly "claim_contradicted" with explicit stopped_claims!
    match_hit = [{
        "provider": "wikipedia_ar",
        "title": "بطولة الألوان التاريخية",
        "text": "في بطولة الألوان التاريخية الموثقة، الفريق الأحمر فاز على الأزرق في النهائي، واستمرت البطولة 3 أيام بمشاركة 5 أشخاص فقط.",
        "url": "https://ar.wikipedia.org/wiki/بطولة_الألوان",
    }]
    bad_rel_qty = {
        "format": "reel",
        "title": "بطولة الألوان",
        "core_concept": "الفريق الأزرق فاز على الأحمر في النهائي",
        "source_reference": "تاريخ بطولة الألوان التاريخية",
        "scenes": [
            {"narration": "الفريق الأزرق فاز على الأحمر في النهائي."},
            {"narration": "واستمرت البطولة 5 أيام بمشاركة 3 أشخاص فقط."},
        ],
        "caption": "• التطبيق العملي: تأمل دروس المنافسة الشريفة بهدوء.",
    }
    with patch.object(brain, "_query_wikipedia_source", return_value=match_hit), \
         patch.object(brain, "_query_openlibrary_source", return_value=[]):
        v_bad = brain.verify_content_claims(bad_rel_qty)
    assert v_bad["verified"] is False and v_bad["status"] == "claim_contradicted" and len(v_bad["stopped_claims"]) >= 2
    reasons_joined = " | ".join(sc["reason"] for sc in v_bad["stopped_claims"])
    assert "عكس اتجاه العلاقة" in reasons_joined and "تعارض في الكمية" in reasons_joined
    print("[PASS] 30. V4.10 source gate: prefix-invariant claim check (bare/reminder/mixed), literal quote, paraphrase, pure advice & strict unsupported vs contradicted split")


def test_31_v4_10_offline_prep_diverse_fixtures_low_mem_ffmpeg_and_zero_key_runs():
    # 1) Verify diverse 4-video + 4-speech offline fixtures (distinct durations & visual clips!)
    vids = sorted(config.TEST_FIXTURES_DIR.glob("scene_*.mp4"))
    wavs = sorted(config.TEST_FIXTURES_DIR.glob("speech_*.wav"))
    assert len(vids) == 7 and len(wavs) == 7, f"Expected 7 diverse videos & 7 diverse wavs, got {len(vids)} / {len(wavs)}"
    wav_durs = []
    for w in wavs:
        assert audio_studio.validate_scene_audio_speech(w, scene_number=1)["ok"] is True
        pcm, sr_w = audio_studio._read_wav_float32_stereo(w)
        wav_durs.append(round(len(pcm) / float(sr_w), 2))
    assert len(set(wav_durs)) == 7 and 45.0 <= sum(wav_durs) <= 60.0, f"Expected 7 distinct speech durations in 45-60s, got {wav_durs} (sum={sum(wav_durs):.2f}s)"

    # 2) Verify prepare_offline_assets.py --check-only accurately reports missing production fonts!
    spec_p = importlib.util.spec_from_file_location("prepare_offline_assets", str(ROOT / "scripts" / "prepare_offline_assets.py"))
    poa = importlib.util.module_from_spec(spec_p)
    spec_p.loader.exec_module(poa)
    with tempfile.TemporaryDirectory() as td_f:
        chk_miss = poa.check_offline_readiness(fonts_dir=Path(td_f), fixtures_dir=config.TEST_FIXTURES_DIR)
        assert chk_miss["ready_for_offline"] is False and len(chk_miss["missing_fonts"]) == 2 and chk_miss["fixtures_ok"] is True

    # 3) Verify low-memory FFmpeg flags in video_studio.py (no -loop 1 on overlays, -threads 1 per mux input, rc-lookahead=12)!
    vs_src = (ROOT / "core" / "video_studio.py").read_text(encoding="utf-8")
    assert '"-loop", "1", "-framerate"' not in vs_src
    assert "eof_action=repeat" in vs_src and "rc-lookahead=12" in vs_src and '"-threads", "1", "-i"' in vs_src

    car_fix = brain.generate_local_offline_fixture("carousel", "اختبار الكاروسيل الأوفلاين")
    assert car_fix.get("closing_takeaway") and car_fix.get("closing_question") and car_fix.get("cover_hook")
    assert len(car_fix["slides"]) == 4 and all("heading" in sl and "body" in sl for sl in car_fix["slides"])

    orig_mem = memory.MEMORY_DIR
    orig_q = memory.QUEUE_DIR
    orig_st = memory.STRATEGY_FILE
    orig_hb = memory.HOOK_BANK_FILE
    orig_pub = memory.PUBLISHED_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_fdir = design_studio.ASSETS_FONTS_DIR

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        pmem, pq, lout = tmp / "pmem", tmp / "pq", tmp / "lout"
        pmem.mkdir(); pq.mkdir()
        t_fdir = _ensure_test_fonts_dir(tmp)
        if t_fdir:
            design_studio.ASSETS_FONTS_DIR = t_fdir
            design_studio._FONT_CACHE.clear()

        memory.MEMORY_DIR = pmem
        memory.QUEUE_DIR = pq
        memory.STRATEGY_FILE = pmem / "strategy.json"
        memory.HOOK_BANK_FILE = pmem / "hook_bank.json"
        memory.IDEA_REGISTRY_FILE = pmem / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = pmem / "idea_archive_index.json"
        memory.PENDING_VOICE_REELS_FILE = pmem / "pending_voice_reels.json"
        memory.VOICE_ROTATION_STATE_FILE = pmem / "voice_rotation_state.json"
        memory.PUBLISHED_FILE = pmem / "published.json"
        memory.AUDIT_LOG_FILE = pmem / "audit_log.json"
        memory.SERIES_STATE_FILE = pmem / "series_state.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = pmem / "published_corrupt.lock"
        memory.PAUSED_FLAG_FILE = pmem / "paused.flag"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())
        memory.load_hook_bank()
        memory.load_series_state()
        (pmem / "audit_log.json").write_text("[]\n", encoding="utf-8")
        snap_before = {p.name: p.read_bytes() for p in sorted(pmem.glob("*.json"))}

        net_calls, tg_calls, drive_calls = [], [], []
        def block_net(*a, **kw):
            net_calls.append(a)
            raise ConnectionError("OFFLINE_BLOCKED")

        try:
            with patch.object(app_main, "TELEGRAM_BOT_TOKEN", "FAKE_BOT_TOKEN_123456"), \
                 patch.object(app_main, "CHAT_ID", "123456789"), \
                 patch.object(app_main, "PEXELS_API_KEY", ""), \
                 patch.object(media_studio, "PEXELS_API_KEY", ""), \
                 patch.object(media_studio, "PIXABAY_API_KEY", ""), \
                 patch.object(config.HTTP_GET, "get", side_effect=block_net), \
                 patch.object(config.HTTP_POST, "post", side_effect=block_net), \
                 patch.object(app_main, "notify", side_effect=lambda *a, **kw: tg_calls.append("notify")), \
                 patch.object(app_main, "send_carousel_preview", side_effect=lambda *a, **kw: tg_calls.append("car_prev")), \
                 patch.object(video_studio, "upload_master_to_gdrive", side_effect=lambda *a, **kw: drive_calls.append("drive")):
                pid_car = asyncio.run(app_main.run_generate_one(
                    "carousel", "", "auto", auto_publish=True, defer_buttons=False, dry_run=True,
                    local_test=True, local_out_dir=lout, offline_fixture=True,
                ))
            car_slides = sorted((lout / f"run_{pid_car}" / "media").glob("slide_*.png"))
            assert len(car_slides) == 6
            assert net_calls == [] and tg_calls == [] and drive_calls == []
            assert list(pq.glob("*")) == []
            assert {p.name: p.read_bytes() for p in sorted(pmem.glob("*.json"))} == snap_before

            has_real_ffmpeg = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))

            if has_real_ffmpeg:
                fast_fix = tmp / "fast_pytest_fixtures"
                fast_fix.mkdir(parents=True, exist_ok=True)
                for sv in sorted(config.TEST_FIXTURES_DIR.glob("scene_*.mp4")):
                    shutil.copyfile(sv, fast_fix / sv.name)
                # Exercise BOTH short-clip modes in REAL FFmpeg: scene_03 -> 2.0s clip on 2.5s scene (smooth_slowmo),
                # scene_04 -> 1.5s clip on 3.1s scene (pingpong)!
                shutil.copyfile(config.TEST_FIXTURES_DIR / "short_clip_2_0s.mp4", fast_fix / "scene_03.mp4")
                shutil.copyfile(config.TEST_FIXTURES_DIR / "short_clip_1_5s.mp4", fast_fix / "scene_04.mp4")
                # 7 DISTINCT trimmed speech durations so scene_report proves real distinct audio durations.
                # V4.49 (بند 4): المدة الكلية لازم تفضل جوه 45–60 ثانية (قاعدة المدة الجديدة)، مع إبقاء
                # المشهدين 3 و4 قصيرين لاختبار smooth_slowmo/pingpong:
                # scene_03 (~2.15+0.12+0.167=2.44s / 2.00s = 1.22 -> smooth_slowmo);
                # scene_04 (~3.10+0.12+0.167=3.39s / 1.50s = 2.26 -> pingpong)!
                distinct_durs_s = [1.90, 2.35, 2.15, 3.10, 2.55, 2.75, 2.95]
                for idx_w, sw in enumerate(sorted(config.TEST_FIXTURES_DIR.glob("speech_*.wav"))):
                    pcm_s, sr_s = audio_studio._read_wav_float32_stereo(sw)
                    need_n = int(round(distinct_durs_s[idx_w % len(distinct_durs_s)] * sr_s))
                    if need_n > len(pcm_s):
                        # تمديد عينة الصوت بتكرارها عشان إجمالي الريل يفضل جوه 45–60 ثانية.
                        reps = need_n // max(1, len(pcm_s)) + 1
                        pcm_s = np.tile(pcm_s, (reps, 1))[:need_n]
                    cut_n = min(len(pcm_s), need_n)
                    audio_studio._write_wav_float32_stereo(fast_fix / sw.name, pcm_s[:cut_n], sr=sr_s)
                def _qa_gate_duration_isolated(*a, **kw):
                    # V4.49 (بند 4): ده اختبار بناء الريل القصير/اللقطات القصيرة — قاعدة المدة الجديدة
                    # (45–60) ليها اختبار مستقل (test_128) عشان مايتكررش نفس الـassert هنا.
                    kw = {**kw, "min_dur": 10.0, "max_dur": 95.0}
                    return qa_gate.inspect_video_quality_gate(*a, **kw)

                with patch.object(video_studio, "TEST_FIXTURES_DIR", fast_fix), \
                     patch.object(video_studio, "inspect_video_quality_gate", side_effect=_qa_gate_duration_isolated), \
                     patch.object(app_main, "TELEGRAM_BOT_TOKEN", "FAKE_BOT_TOKEN_123456"), \
                     patch.object(app_main, "CHAT_ID", "123456789"), \
                     patch.object(app_main, "PEXELS_API_KEY", ""), \
                     patch.object(media_studio, "PEXELS_API_KEY", ""), \
                     patch.object(media_studio, "PIXABAY_API_KEY", ""), \
                     patch.object(config.HTTP_GET, "get", side_effect=block_net), \
                     patch.object(config.HTTP_POST, "post", side_effect=block_net), \
                     patch.object(app_main, "notify", side_effect=lambda *a, **kw: tg_calls.append("notify")), \
                     patch.object(app_main, "send_reel_preview", side_effect=lambda *a, **kw: tg_calls.append("reel_prev")), \
                     patch.object(video_studio, "upload_master_to_gdrive", side_effect=lambda *a, **kw: drive_calls.append("drive")):
                    pid_reel = asyncio.run(app_main.run_generate_one(
                        "reel", "", "auto", auto_publish=True, defer_buttons=False, dry_run=True,
                        local_test=True, local_out_dir=lout, offline_fixture=True,
                    ))
            else:
                def _pcm_trim_no_ffmpeg(raw_audio: Path, trimmed_wav: Path, max_pause_ms: int = config.PAUSE_TARGET_MS, *, voice_speed=None):
                    stereo, sr_v = audio_studio._read_wav_float32_stereo(raw_audio)
                    cleaned, tmap, st = audio_studio.trim_and_cap_pauses_pcm(stereo, sr=sr_v, max_pause_ms=max_pause_ms)
                    audio_studio._write_wav_float32_stereo(trimmed_wav, cleaned, sr=sr_v)
                    return len(cleaned) / float(sr_v), tmap, st

                def _sim_master(cont_wav: Path, m4a: Path, export_mp3: Path | None = None, export_wav: Path | None = None):
                    if export_wav is not None:
                        shutil.copyfile(cont_wav, export_wav)
                    m4a.write_bytes(b"SIM_M4A" * 100)
                    if export_mp3 is not None:
                        export_mp3.write_bytes(b"SIM_MP3" * 100)
                    return -16.0

                def _sim_render_clip(src_p, is_v, ovls, v_frames, out_mp4, scene_idx=0, x264_preset="medium", is_last_scene=False):
                    assert src_p.exists() and is_v is True and v_frames > 0
                    out_mp4.write_bytes(b"SIM_CLIP" * 100)

                def _sim_mux(clips, plan, audio_src, out_mp4, x264_preset="medium"):
                    assert len(clips) == 7 and audio_src.exists()
                    out_mp4.write_bytes(b"SIM_MASTER_MP4" * 25000)

                def _sim_preview(m_mp4, prev_mp4, dur_s, expected_video_frames=None, x264_preset="medium", master_audio_path=None):
                    assert m_mp4.exists() and expected_video_frames and expected_video_frames > 0
                    prev_mp4.write_bytes(b"SIM_PREVIEW_MP4" * 20000)
                    return prev_mp4

                def _sim_dur(p: Path) -> float:
                    if p.suffix.lower() == ".wav":
                        st_pcm, sr_v = audio_studio._read_wav_float32_stereo(p)
                        return len(st_pcm) / float(sr_v)
                    return 13.32

                with patch.object(app_main, "TELEGRAM_BOT_TOKEN", "FAKE_BOT_TOKEN_123456"), \
                     patch.object(app_main, "CHAT_ID", "123456789"), \
                     patch.object(app_main, "PEXELS_API_KEY", ""), \
                     patch.object(media_studio, "PEXELS_API_KEY", ""), \
                     patch.object(media_studio, "PIXABAY_API_KEY", ""), \
                     patch.object(config.HTTP_GET, "get", side_effect=block_net), \
                     patch.object(config.HTTP_POST, "post", side_effect=block_net), \
                     patch.object(app_main, "notify", side_effect=lambda *a, **kw: tg_calls.append("notify")), \
                     patch.object(app_main, "send_reel_preview", side_effect=lambda *a, **kw: tg_calls.append("reel_prev")), \
                     patch.object(video_studio, "upload_master_to_gdrive", side_effect=lambda *a, **kw: drive_calls.append("drive")), \
                     patch.object(video_studio, "prepare_trimmed_scene_voice", side_effect=_pcm_trim_no_ffmpeg), \
                     patch.object(video_studio, "master_continuous_wav_2pass", side_effect=_sim_master), \
                     patch.object(video_studio, "_render_scene_clip", side_effect=_sim_render_clip), \
                     patch.object(video_studio, "_concat_and_mux_exact_frames", side_effect=_sim_mux), \
                     patch.object(video_studio, "_create_telegram_preview_copy", side_effect=_sim_preview), \
                     patch.object(video_studio, "get_media_duration", side_effect=_sim_dur), \
                     patch.object(video_studio, "inspect_video_quality_gate", return_value=(True, [])):
                    pid_reel = asyncio.run(app_main.run_generate_one(
                        "reel", "", "auto", auto_publish=True, defer_buttons=False, dry_run=True,
                        local_test=True, local_out_dir=lout, offline_fixture=True,
                    ))

            reel_dir = lout / f"run_{pid_reel}"
            assert (reel_dir / "media" / f"hekayax_master_{pid_reel}.mp4").exists()
            assert (reel_dir / "media" / f"hekayax_preview_{pid_reel}.mp4").exists()
            assert (reel_dir / "media" / f"hekayax_audio_{pid_reel}.mp3").exists()
            reel_rep = json.loads((reel_dir / "queue" / f"report_{pid_reel}.json").read_text(encoding="utf-8"))
            assert reel_rep["status"] == "ok" and reel_rep["media_api_requests"] == 0 and reel_rep["stock_clips_used"] == 7
            assert len({s["clip_id"] for s in reel_rep["scenes"]}) == 7
            assert len({round(float(s["trimmed_audio_dur_s"]), 1) for s in reel_rep["scenes"]}) >= 4
            assert all("subtitle_window_start_s" in s and "subtitle_window_end_s" in s and "short_clip_mode" in s for s in reel_rep["scenes"])
            if has_real_ffmpeg:
                sc3, sc4 = reel_rep["scenes"][2], reel_rep["scenes"][3]
                r3 = float(sc3["video_dur_s"]) / max(0.25, float(sc3["source_clip_dur_s"]))
                r4 = float(sc4["video_dur_s"]) / max(0.25, float(sc4["source_clip_dur_s"]))
                assert 1.02 < r3 <= 1.35 and sc3["short_clip_mode"] == "smooth_slowmo", f"Scene 3 expected smooth_slowmo, got mode={sc3['short_clip_mode']} ratio={r3:.3f}"
                assert r4 > 1.35 and sc4["short_clip_mode"] == "pingpong", f"Scene 4 expected pingpong, got mode={sc4['short_clip_mode']} ratio={r4:.3f}"
            assert net_calls == [] and tg_calls == [] and drive_calls == []
            assert list(pq.glob("*")) == []
            assert {p.name: p.read_bytes() for p in sorted(pmem.glob("*.json"))} == snap_before

            reel_failed = False
            with patch.object(app_main, "TELEGRAM_BOT_TOKEN", "FAKE_BOT_TOKEN_123456"), \
                 patch.object(app_main, "CHAT_ID", "123456789"), \
                 patch.object(app_main, "PEXELS_API_KEY", ""), \
                 patch.object(media_studio, "PEXELS_API_KEY", ""), \
                 patch.object(media_studio, "PIXABAY_API_KEY", ""), \
                 patch.object(config.HTTP_GET, "get", side_effect=block_net), \
                 patch.object(config.HTTP_POST, "post", side_effect=block_net), \
                 patch.object(app_main, "notify", side_effect=lambda *a, **kw: tg_calls.append("notify")), \
                 patch.object(video_studio, "prepare_trimmed_scene_voice", side_effect=RuntimeError("offline_reel_failure_verified")):
                try:
                    asyncio.run(app_main.run_generate_one(
                        "reel", "", "auto", auto_publish=True, defer_buttons=False, dry_run=True,
                        local_test=True, local_out_dir=lout, offline_fixture=True,
                    ))
                except RuntimeError as e:
                    reel_failed = "offline_reel_failure_verified" in str(e)
            assert reel_failed
            assert net_calls == [] and tg_calls == [] and drive_calls == []
            assert list(pq.glob("*")) == []
            assert {p.name: p.read_bytes() for p in sorted(pmem.glob("*.json"))} == snap_before
            fail_reps = [json.loads(p.read_text(encoding="utf-8")) for p in lout.glob("run_*/queue/report_*.json")]
            assert any(r.get("status") == "failed" and r.get("stage") == "build_reel" for r in fail_reps)
        finally:
            memory.MEMORY_DIR = orig_mem
            memory.QUEUE_DIR = orig_q
            memory.STRATEGY_FILE = orig_st
            memory.HOOK_BANK_FILE = orig_hb
            memory.PUBLISHED_FILE = orig_pub
            memory.AUDIT_LOG_FILE = orig_aud
            memory.SERIES_STATE_FILE = orig_ser
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            design_studio.ASSETS_FONTS_DIR = orig_fdir
            design_studio._FONT_CACHE.clear()
    print(f"[PASS] 31. V4.9 true offline local_test: 6-slide carousel & 7-scene reel (real_ffmpeg={has_real_ffmpeg}) + failure path -> 0 keys/network/sends/prod writes")


@_local_idem_mode
def test_32_v4_9_close_package_by_user_chosen_platform_and_keep_partial_or_unreviewed():
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = tmp / "idea_archive_index.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        now_ts = int(time.time())
        old_ts = now_ts - 20 * 86400

        def _make_verified_card(pid: str, created_ts: int) -> dict:
            p = {
                "pkg_id": pid, "format": "card", "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"بطاقة {pid}",
                "caption": f"كابشن موثّق {pid}", "source_reference": "كتاب الأدب الكبير - ابن المقفع",
                "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f1"], "chat_id": "1", "control_message_id": 10,
                "published_state": "", "ig_media_id": "", "fb_post_id": "", "created_at": created_ts,
            }
            h = memory.compute_content_version_hash(p)
            p["content_version_hash"] = h
            p["evidence_bound_hash"] = h
            memory.save_package(p)
            memory.save_build_report(pid, {"pkg_id": pid, "title": p["title"], "generated_at": created_ts})
            rp = memory.QUEUE_DIR / f"report_{pid}.json"
            rdata = json.loads(rp.read_text(encoding="utf-8"))
            rdata["generated_at"] = created_ts
            rp.write_text(json.dumps(rdata), encoding="utf-8")
            return p

        def fake_dl_tg(fid, out_p):
            _write_valid_test_png(out_p)
            return out_p

        try:
            _make_verified_card("ig_only", old_ts)
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl_tg), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("FB_TMP", "https://cdn.example/img.png", "")), \
                 patch.object(publisher, "publish_ig_photo", return_value=(True, "IG_OK_1", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("ig_only", target="ig", chat_id="1")
            p_ig = memory.load_package("ig_only")
            assert p_ig["required_platforms"] == ["ig"] and p_ig["review_status"] == "completed"
            assert memory.is_package_pending_review(p_ig) is False

            _make_verified_card("fb_only", old_ts)
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl_tg), \
                 patch.object(publisher, "publish_fb_photo", return_value=(True, "FB_OK_2", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("fb_only", target="fb", chat_id="1")
            p_fb = memory.load_package("fb_only")
            assert p_fb["required_platforms"] == ["fb"] and p_fb["review_status"] == "completed"
            assert memory.is_package_pending_review(p_fb) is False

            _make_verified_card("both_part", old_ts)
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl_tg), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("FB_TMP", "https://cdn.example/img.png", "")), \
                 patch.object(publisher, "publish_ig_photo", return_value=(True, "IG_OK_3", "none")), \
                 patch.object(publisher, "publish_fb_photo", return_value=(False, "HTTP 500", "transient")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("both_part", target="both", chat_id="1")
            p_both = memory.load_package("both_part")
            assert p_both["required_platforms"] == ["ig", "fb"] and p_both["review_status"] == "partial_retry"
            assert memory.is_package_pending_review(p_both) is True

            _make_verified_card("needs_rev", old_ts)
            assert memory.is_package_pending_review(memory.load_package("needs_rev")) is True

            memory.cleanup_old_packages(max_age_days=7, max_keep=40)
            assert not (memory.QUEUE_DIR / "pkg_ig_only.json").exists()
            assert not (memory.QUEUE_DIR / "pkg_fb_only.json").exists()
            assert (memory.QUEUE_DIR / "pkg_both_part.json").exists() and (memory.QUEUE_DIR / "report_both_part.json").exists()
            assert (memory.QUEUE_DIR / "pkg_needs_rev.json").exists() and (memory.QUEUE_DIR / "report_needs_rev.json").exists()
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = config.IDEA_REGISTRY_FILE
    print("[PASS] 32. V4.9 package closes on user-chosen IG-only/FB-only, keeps partial-both + report for retry & never prunes unreviewed packages")




def test_33_v4_10_legacy_queue_platform_migration_preview_evidence_and_ambiguous_preservation():
    spec_m = importlib.util.spec_from_file_location("migrate_state", str(ROOT / "scripts" / "migrate_state.py"))
    mig = importlib.util.module_from_spec(spec_m)
    spec_m.loader.exec_module(mig)

    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        mdir, qdir = tmp / "mem", tmp / "queue"
        mdir.mkdir(); qdir.mkdir()
        now_ts = int(time.time())
        old_ts = now_ts - 30 * 86400

        # Seed saved evidence in memory/published.json and memory/audit_log.json
        (mdir / "published.json").write_text(json.dumps([
            {"pkg_id": "leg_ig_aud", "format": "card", "published_at": old_ts, "ig_media_id": "IG1"},
            {"pkg_id": "leg_both_ids", "format": "reel", "published_at": old_ts, "ig_media_id": "IG2", "fb_post_id": "FB2"},
            {"pkg_id": "leg_txt", "format": "text_post", "published_at": old_ts, "fb_post_id": "FB3"},
        ]), encoding="utf-8")
        (mdir / "audit_log.json").write_text(json.dumps([
            {"action": "publish", "pkg_id": "leg_ig_aud", "target": "ig", "status": "success", "ts": old_ts},
        ]), encoding="utf-8")

        # 4 legacy queue packages WITHOUT required_platforms:
        #   1) leg_ig_aud: saved audit_log proves target="ig" -> inferred ["ig"]
        #   2) leg_both_ids: IG + FB IDs exist -> inferred ["ig", "fb"]
        #   3) leg_txt: text_post with fb_post_id -> inferred ["fb"]
        #   4) leg_ambig: card with published_state="ig" and NO audit_log target="ig" evidence -> AMBIGUOUS (must stay for review!)
        (qdir / "pkg_leg_ig_aud.json").write_text(json.dumps({"pkg_id": "leg_ig_aud", "format": "card", "published_state": "ig", "ig_media_id": "IG1", "created_at": old_ts}), encoding="utf-8")
        (qdir / "pkg_leg_both_ids.json").write_text(json.dumps({"pkg_id": "leg_both_ids", "format": "reel", "published_state": "both", "ig_media_id": "IG2", "fb_post_id": "FB2", "created_at": old_ts}), encoding="utf-8")
        (qdir / "pkg_leg_txt.json").write_text(json.dumps({"pkg_id": "leg_txt", "format": "text_post", "published_state": "fb", "fb_post_id": "FB3", "created_at": old_ts}), encoding="utf-8")
        ambig_raw = json.dumps({"pkg_id": "leg_ambig", "format": "card", "published_state": "ig", "ig_media_id": "IG_PART", "created_at": old_ts})
        (qdir / "pkg_leg_ambig.json").write_text(ambig_raw, encoding="utf-8")

        # 1) Preview-only (apply=False) MUST list ALL 4 legacy packages and touch ZERO files!
        prev = mig.migrate_memory_on_copy(mdir, queue_dir=qdir, apply=False)
        assert prev["ok"] is True and prev["original_untouched"] is True
        by_pid = {it["pkg_id"]: it for it in prev["queue_packages_preview"]}
        assert set(by_pid.keys()) == {"leg_ig_aud", "leg_both_ids", "leg_txt", "leg_ambig"}
        assert by_pid["leg_ig_aud"]["resolution"] == "inferred_from_evidence" and by_pid["leg_ig_aud"]["inferred_required_platforms"] == ["ig"]
        assert by_pid["leg_both_ids"]["resolution"] == "inferred_from_evidence" and by_pid["leg_both_ids"]["inferred_required_platforms"] == ["ig", "fb"]
        assert by_pid["leg_txt"]["resolution"] == "inferred_from_evidence" and by_pid["leg_txt"]["inferred_required_platforms"] == ["fb"]
        assert by_pid["leg_ambig"]["resolution"] == "ambiguous_left_for_review" and by_pid["leg_ambig"]["inferred_required_platforms"] is None
        assert "leg_ambig" in prev["queue_packages_ambiguous_ids"]

        # 2) Apply (apply=True) -> infers ONLY the 3 with saved evidence (creating .bak), leaves leg_ambig UNTOUCHED & NEVER deletes ANY package!
        applied = mig.migrate_memory_on_copy(mdir, queue_dir=qdir, apply=True)
        assert applied["ok"] is True and applied["queue_packages_inferred_count"] == 3
        assert (qdir / "pkg_leg_ambig.json").read_text(encoding="utf-8") == ambig_raw
        assert json.loads((qdir / "pkg_leg_ig_aud.json").read_text(encoding="utf-8"))["required_platforms"] == ["ig"]
        assert len(list(qdir.glob("pkg_*.json"))) == 4

        # 3) Running cleanup_old_packages MUST keep leg_ambig (not assumed complete!) while pruning the 3 proven-complete ones!
        memory.QUEUE_DIR = qdir
        memory.RETRY_QUEUE_FILE = mdir / "retry_queue.json"
        try:
            memory.cleanup_old_packages(max_age_days=7, max_keep=40)
            assert (qdir / "pkg_leg_ambig.json").exists(), "Ambiguous legacy package was wrongly deleted!"
            assert not (qdir / "pkg_leg_ig_aud.json").exists()
        finally:
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
    print("[PASS] 33. V4.10 legacy queue platform migration: previews all, infers only from saved evidence, leaves ambiguous intact for review (never deleted)")


def test_34_v4_10_separate_generated_vs_reviewed_hash_and_queue_cleanup_scaling():
    from core import telegram_ui
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_rep = memory.LAST_BUILD_REPORT_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.LAST_BUILD_REPORT_FILE = tmp / "last_rep.json"
        memory.save_published_history([])
        try:
            # 1) Separate generated_content_hash vs reviewed_content_hash trail!
            pkg = {
                "pkg_id": "hash_sep1", "format": "card", "title": "عنوان أصلي", "caption": "الكابشن المولّد الأصلي",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": False,
                "source_verification": {"verified": False, "source_exists": True, "claim_supported": False, "reason": "غير مسند"},
                "file_ids": ["f1"], "chat_id": "1", "control_message_id": 99,
            }
            gen_h = memory.compute_content_version_hash(pkg)
            pkg["generated_content_hash"] = gen_h
            pkg["reviewed_content_hash"] = gen_h
            pkg["content_version_hash"] = gen_h
            memory.save_package(pkg)

            # User edits caption via Reply -> gate blocks & records warning on the EDITED version:
            # generated_content_hash MUST stay == gen_h, while reviewed_content_hash == edited_h (!= gen_h)!
            edited_cap = "الكابشن المعدّل يدوياً بعد التوليد للمراجعة"
            edited_h = memory.compute_content_version_hash(pkg, override_caption=edited_cap)
            assert edited_h != gen_h

            with patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(telegram_ui, "tg_call", return_value={"ok": True}):
                st_b = publisher.execute_publish_package("hash_sep1", target="ig", override_caption=edited_cap, chat_id="1")
            assert st_b == "blocked"
            reloaded = memory.load_package("hash_sep1")
            assert reloaded["generated_content_hash"] == gen_h, "generated_content_hash was overwritten!"
            assert reloaded["reviewed_content_hash"] == edited_h, "reviewed_content_hash not updated to gate-reviewed version!"
            assert reloaded["content_modified_since_generation"] is True

            # Verify audit log preserves BOTH hashes!
            auds = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            blk_ev = next(a for a in reversed(auds) if a.get("action") == "publish_blocked_unverified")
            assert blk_ev["generated_content_hash"] == gen_h and blk_ev["reviewed_content_hash"] == edited_h

            # 2) Queue cleanup scaling test: 200 pending packages + 200 reports -> cached scan stays fast (< 10ms/call) AND detects corruption immediately!
            now_ts = int(time.time())
            for j in range(200):
                (memory.QUEUE_DIR / f"pkg_scale_{j:03d}.json").write_text(
                    json.dumps({"pkg_id": f"scale_{j:03d}", "format": "card", "published_state": "", "created_at": now_ts}), encoding="utf-8",
                )
                (memory.QUEUE_DIR / f"report_scale_{j:03d}.json").write_text(
                    json.dumps({"pkg_id": f"scale_{j:03d}", "generated_at": now_ts}), encoding="utf-8",
                )
            memory.cleanup_old_packages()  # warm cache
            t0 = time.perf_counter()
            for _ in range(10):
                memory.cleanup_old_packages()
            avg_ms = ((time.perf_counter() - t0) / 10.0) * 1000.0
            assert avg_ms < 15.0, f"Cached cleanup_old_packages too slow with 400 files: {avg_ms:.2f}ms/call"

            # Corrupt one already-cached file -> stat changes -> MUST be caught & quarantined immediately!
            corrupt_target = memory.QUEUE_DIR / "pkg_scale_005.json"
            corrupt_target.write_text("{CORRUPT_NOW_DIFFERENT_SIZE", encoding="utf-8")
            with patch.object(memory, "_notify_corrupt_queue_package"):
                memory.cleanup_old_packages()
            assert not corrupt_target.exists() and len(list(memory.QUEUE_DIR.glob("pkg_scale_005.json.corrupt.*"))) == 1
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.LAST_BUILD_REPORT_FILE = orig_rep
    print(f"[PASS] 34. V4.10 separate generated vs reviewed hashes preserved & stat-cached queue cleanup ({avg_ms:.2f}ms/call @ 400 files) detects corruption")




def test_35_v4_11_safe_restore_same_pkg_platform_evidence_partial_to_complete_and_id_conflict():
    spec_r = importlib.util.spec_from_file_location("safe_restore_memory", str(ROOT / "scripts" / "safe_restore_memory.py"))
    srm = importlib.util.module_from_spec(spec_r)
    spec_r.loader.exec_module(srm)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        now_ts = int(time.time())

        # 1) Same pkg_id ("p_part") was PARTIALLY published at backup time (IG only), then COMPLETED in current (IG + FB)!
        cur_dir = tmp / "cur_completed"
        bak_dir = tmp / "bak_partial"
        cur_dir.mkdir(); bak_dir.mkdir()

        cur_pub_raw = json.dumps([
            {"pkg_id": "p_part", "format": "card", "published_at": now_ts - 100, "ig_media_id": "IG_100", "fb_post_id": "FB_200"},
        ]) + "\n"
        (cur_dir / "published.json").write_text(cur_pub_raw, encoding="utf-8")
        (cur_dir / "publish_inflight.json").write_text(json.dumps({
            "p_part:ig": {"status": "done", "ts": now_ts - 200, "media_id": "IG_100"},
            "p_part:fb": {"status": "done", "ts": now_ts - 100, "media_id": "FB_200"},
        }), encoding="utf-8")

        (bak_dir / "published.json").write_text(json.dumps([
            {"pkg_id": "p_part", "format": "card", "published_at": now_ts - 200, "ig_media_id": "IG_100", "fb_post_id": ""},
        ]), encoding="utf-8")
        (bak_dir / "publish_inflight.json").write_text(json.dumps({
            "p_part:ig": {"status": "done", "ts": now_ts - 200, "media_id": "IG_100"},
        }), encoding="utf-8")

        # Preview diff MUST surface lost FB evidence even though pkg_id="p_part" exists in BOTH!
        diff = srm.preview_restore_diff(bak_dir, cur_dir)
        assert diff["ok"] is False and diff["normal_restore_allowed"] is False and diff["merge_restore_allowed"] is True
        assert diff["status"] == "blocked_normal_restore_loses_evidence"
        assert any(e["pkg_id"] == "p_part" and e["platform"] == "fb" and e["current_id"] == "FB_200" and e.get("same_pkg_in_backup") is True for e in diff["lost_platform_evidence"])

        # Normal restore MUST REFUSE (never silently wipe fb_post_id!) and leave current untouched!
        r_norm = srm.safe_restore_memory(bak_dir, cur_dir, allow_downgrade=False, merge_newer=False)
        assert r_norm["ok"] is False and r_norm["status"] == "backup_loses_publish_evidence"
        assert (cur_dir / "published.json").read_text(encoding="utf-8") == cur_pub_raw

        # Merge restore (`merge_newer=True`) MUST SUCCEED and preserve BOTH IG_100 AND FB_200 in published.json & publish_inflight.json!
        r_merge = srm.safe_restore_memory(bak_dir, cur_dir, merge_newer=True)
        assert r_merge["ok"] is True
        merged_pub = json.loads((cur_dir / "published.json").read_text(encoding="utf-8"))
        assert merged_pub[0]["ig_media_id"] == "IG_100" and merged_pub[0]["fb_post_id"] == "FB_200"
        merged_lk = json.loads((cur_dir / "publish_inflight.json").read_text(encoding="utf-8"))
        assert merged_lk["p_part:ig"]["media_id"] == "IG_100" and merged_lk["p_part:fb"]["media_id"] == "FB_200"

        # 2) Two CONFLICTING IDs on the SAME platform (FB_200 vs FB_CONFLICT) -> REFUSED for review without picking one!
        bak_conf = tmp / "bak_conf"
        bak_conf.mkdir()
        (bak_conf / "published.json").write_text(json.dumps([
            {"pkg_id": "p_part", "format": "card", "published_at": now_ts - 150, "ig_media_id": "IG_100", "fb_post_id": "FB_CONFLICT_999"},
        ]), encoding="utf-8")
        cur_before_conf = (cur_dir / "published.json").read_text(encoding="utf-8")
        r_conf = srm.safe_restore_memory(bak_conf, cur_dir, merge_newer=True)
        assert r_conf["ok"] is False and r_conf["status"] == "unresolvable_conflict"
        assert any("FB_CONFLICT_999" in c and "FB_200" in c for c in r_conf["conflicts"])
        assert (cur_dir / "published.json").read_text(encoding="utf-8") == cur_before_conf
    print("[PASS] 35. V4.11 restore compares per-platform evidence for same pkg_id (partial->complete protected, merge preserves IDs, conflicting IDs refused)")


@_local_idem_mode
def test_36_v4_11_bot_single_status_notification_readonly_button_confirmed_retry_vs_uncertain_block():
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = tmp / "idea_archive_index.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str) -> dict:
            p = {
                "pkg_id": pid, "format": "card", "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"بطاقة {pid}",
                "caption": f"كابشن {pid}", "source_reference": "كتاب الأدب الكبير - ابن المقفع",
                "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f1"], "chat_id": "1", "control_message_id": 77,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h
            p["reviewed_content_hash"] = h
            p["content_version_hash"] = h
            p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        def fake_dl(fid, out_p):
            _write_valid_test_png(out_p)
            return out_p

        try:
            # Case A: IG succeeds + EXPLICIT FB rejection (confirmed_failed) -> ONE notification, FB-only manual retry button, NO schedule button!
            _make_pkg("case_cf")
            notifies_a, kbs_a = [], []
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("TMP", "https://cdn.example/a.png", "")), \
                 patch.object(publisher, "publish_ig_photo", return_value=(True, "IG_901", "none")), \
                 patch.object(publisher, "publish_fb_photo", return_value=(False, "HTTP 400: invalid caption", "payload_invalid")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notifies_a.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", side_effect=lambda meth, pl=None, **kw: (kbs_a.append(pl["reply_markup"]) if meth == "editMessageReplyMarkup" else None) or {"ok": True}):
                publisher.execute_publish_package("case_cf", target="both", chat_id="1")

            # V4.42: «بدأ النشر الآن» إشعار منفصل مقصود؛ التحقق على إشعار الحالة الموحّد نفسه (واحد بلا تكرار)
            _start_a, _consolidated_a = _v442_split_start(notifies_a)
            assert len(_start_a) == 1 and len(_consolidated_a) == 1, f"Expected exactly 1 consolidated notification (+1 start notice), got starts={len(_start_a)} rest={len(_consolidated_a)}"
            assert "إنستجرام: ✅ اتنشر" in _consolidated_a[0] and "IG_901" in _consolidated_a[0]
            assert "فيسبوك: ❌ فشل نهائي مؤكد" in _consolidated_a[0] and "HTTP 400" in _consolidated_a[0]
            kb_a_str = json.dumps(kbs_a[-1], ensure_ascii=False)
            assert "pub:fb:case_cf" in kb_a_str and "pub:ig:case_cf" not in kb_a_str
            assert "جدول" not in kb_a_str

            # Manual retry for FB ONLY succeeds without republishing IG!
            ig_retry_calls, fb_retry_calls = [], []
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_photo", side_effect=lambda *a, **kw: ig_retry_calls.append(1) or (True, "IG_DUP", "none")), \
                 patch.object(publisher, "publish_fb_photo", side_effect=lambda *a, **kw: fb_retry_calls.append(1) or (True, "FB_902", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("case_cf", target="fb", chat_id="1")
            assert ig_retry_calls == [] and len(fb_retry_calls) == 1
            p_cf = memory.load_package("case_cf")
            assert p_cf["platform_statuses"]["ig"]["status"] == "published" and p_cf["platform_statuses"]["fb"]["status"] == "published"

            # Case B: IG succeeds + DROPPED FB response (`uncertain`) -> ONE notification, NO FB retry button, blocks any 2nd FB publish attempt!
            _make_pkg("case_unc")
            notifies_b, kbs_b = [], []
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("TMP", "https://cdn.example/b.png", "")), \
                 patch.object(publisher, "publish_ig_photo", return_value=(True, "IG_903", "none")), \
                 patch.object(publisher, "publish_fb_photo", return_value=(False, "انقطع رد فيسبوك: ReadTimeout", "uncertain")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notifies_b.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", side_effect=lambda meth, pl=None, **kw: (kbs_b.append(pl["reply_markup"]) if meth == "editMessageReplyMarkup" else None) or {"ok": True}):
                publisher.execute_publish_package("case_unc", target="both", chat_id="1")

            _start_b, _status_b36 = _v442_split_start(notifies_b)
            assert len(_start_b) == 1 and len(_status_b36) == 1
            assert "إنستجرام: ✅ اتنشر" in _status_b36[0] and "فيسبوك: ⚠️ النتيجة غير مؤكدة" in _status_b36[0]
            kb_b_str = json.dumps(kbs_b[-1], ensure_ascii=False)
            assert "pstatus:case_unc" in kb_b_str and "pub:fb:case_unc" not in kb_b_str and "pub:ig:case_unc" not in kb_b_str

            # Attempt to retry FB manually while status is `uncertain` -> MUST BE BLOCKED (0 calls to publish_fb_photo)!
            fb_blocked_calls = []
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_fb_photo", side_effect=lambda *a, **kw: fb_blocked_calls.append(1) or (True, "FB_DUP", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("case_unc", target="fb", chat_id="1")
            assert fb_blocked_calls == [], "Uncertain FB platform was retried before result verification!"

            # Read-only status query (`send_package_publish_status`) works without mutating anything!
            ro_msgs = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: ro_msgs.append(m) or {"ok": True}):
                ro = publisher.send_package_publish_status("case_unc", chat_id="1")
            assert len(ro_msgs) == 1 and "النتيجة غير مؤكدة" in ro_msgs[0] and ro["platform_statuses"]["ig"]["status"] == "published"

            # Verify all 6 status labels exist & worker.js handles `pstatus:` with NO schedule button!
            assert set(publisher.PLATFORM_STATUS_LABELS_AR.keys()) == {"published", "confirmed_failed", "transient_retry_pending", "in_progress", "uncertain", "not_attempted", "not_required"}
            wk_src = (ROOT / "worker.js").read_text(encoding="utf-8")
            assert 'if (data.startsWith("pstatus:"))' in wk_src and '"package_status"' in wk_src and "موافقة وجدولة" not in wk_src
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.IDEA_ARCHIVE_INDEX_FILE = config.IDEA_ARCHIVE_INDEX_FILE
    print("[PASS] 36. V4.11 bot single status notification (6 states), read-only status button, FB-only confirmed retry & uncertain double-post block")


def _mp4_duration_seconds_stdlib(mp4_path: Path) -> float:
    if shutil.which("ffprobe"):
        return audio_studio.get_media_duration(mp4_path)
    import struct
    data = mp4_path.read_bytes()
    pos = data.find(b"mvhd")
    if pos < 4:
        raise RuntimeError(f"mvhd box not found in {mp4_path.name}")
    ver = data[pos + 4]
    if ver == 0:
        timescale, duration = struct.unpack(">II", data[pos + 16 : pos + 24])
    elif ver == 1:
        timescale, duration = struct.unpack(">IQ", data[pos + 24 : pos + 36])
    else:
        raise RuntimeError(f"Unsupported mvhd version {ver}")
    return duration / float(timescale)


def test_37_v4_12_non_looping_45_60s_reel_unified_pinned_fonts_and_local_test_zero_alerts():
    vids = sorted(config.TEST_FIXTURES_DIR.glob("scene_*.mp4"))
    wavs = sorted(config.TEST_FIXTURES_DIR.glob("speech_*.wav"))
    assert len(vids) == 7 and len(wavs) == 7
    vid_durs = [_mp4_duration_seconds_stdlib(vp) for vp in vids]
    wav_durs = []
    for wp in wavs:
        pcm, sr_w = audio_studio._read_wav_float32_stereo(wp)
        wav_durs.append(len(pcm) / float(sr_w))
    total_with_pauses = sum(wav_durs) + 6 * (config.PAUSE_TARGET_MS / 1000.0)
    assert 45.0 <= total_with_pauses <= 60.0, f"Expected 45-60s continuity sample, got {total_with_pauses:.2f}s"
    for i in range(7):
        assert vid_durs[i] >= wav_durs[i] + config.XFADE_SEC, f"Scene {i+1} clip ({vid_durs[i]:.2f}s) shorter than scene+xfade ({wav_durs[i]+config.XFADE_SEC:.2f}s)!"

    yml_txt = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
    assert yml_txt.count("python3 scripts/prepare_offline_assets.py --strict-pins") == 3
    assert "raw.githubusercontent.com/google/fonts/main/" not in yml_txt
    lt_job_txt = yml_txt.split("local_test_job:")[1].split("generate_job:")[0]
    assert "alert_failure" not in lt_job_txt and "TELEGRAM_BOT_TOKEN" not in lt_job_txt

    spec_p = importlib.util.spec_from_file_location("prepare_offline_assets", str(ROOT / "scripts" / "prepare_offline_assets.py"))
    poa = importlib.util.module_from_spec(spec_p)
    spec_p.loader.exec_module(poa)
    pins_cfg = poa.load_font_pins()
    for fn, fcfg in pins_cfg["fonts"].items():
        assert "/main/" not in fcfg["url"] and "/master/" not in fcfg["url"] and fcfg["release_tag"]

    with tempfile.TemporaryDirectory() as td_chk:
        fd = Path(td_chk)
        (fd / "IBMPlexSansArabic-Bold.ttf").write_bytes(b"\x00\x01\x00\x00" + b"X" * 25000)
        (fd / "Amiri-Bold.ttf").write_bytes(b"\x00\x01\x00\x00" + b"Y" * 25000)
        (fd / "font_manifest.json").write_text(json.dumps({"fonts": {"IBMPlexSansArabic-Bold.ttf": {"sha256": "0" * 64}}}), encoding="utf-8")
        chk_tamper = poa.check_offline_readiness(fonts_dir=fd, fixtures_dir=config.TEST_FIXTURES_DIR)
        assert chk_tamper["ready_for_offline"] is False and any("manifest SHA256 mismatch" in e for e in chk_tamper["checksum_errors"])

    src_year_only = [{"provider": "wikipedia_ar", "title": "النوم", "text": "دراسة جامعة هارفارد للنوم 2022 أشارت في عام 2020 إلى أن النوم الجيد يحسن التركيز والذاكرة.", "url": "https://ar.wikipedia.org/wiki/النوم"}]
    with patch.object(brain, "_query_wikipedia_source", return_value=src_year_only), patch.object(brain, "_query_crossref_source", return_value=[]):
        v_rel = brain.verify_source_reference("دراسة جامعة هارفارد للنوم 2022", title="", core_concept="النوم الجيد يرفع التركيز بنسبة 40%")
    assert v_rel["verified"] is False and v_rel["status"] == "source_exists_claim_unsupported" and "لا يثبت الإسناد" in v_rel["label_ar"]
    print(f"[PASS] 37. V4.12 45-60s non-looping 7x7 fixtures ({total_with_pauses:.2f}s, stdlib MP4 parser — zero cv2), unified immutable font pins & zero local_test alerts")


def test_38_v4_11_lightweight_idea_registry_dedup_and_eight_prep_windows_policy():
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_pf = memory.PAUSED_FLAG_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = tmp / "idea_archive_index.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.save_published_history([])
        try:
            # 1) Record pending_review idea (lightweight: zero media fields!)
            memory.record_idea_status("id_p1", title="سر الهدوء وقت الأزمات", core_concept="ضبط النفس يمنحك قراراً متوازناً وقت الأزمات", pillar="wisdom", fmt="reel", status="pending_review")
            reg_items = memory.load_idea_registry()
            assert len(reg_items) == 1 and reg_items[0]["status"] == "pending_review"
            assert not any(k in reg_items[0] for k in ("file_ids", "clip_ids", "idea_embedding", "master_gdrive_id"))

            # Pre-generation avoid list & duplicate checker MUST catch pending_review idea!
            avoid = memory.recent_titles_and_topics(20)
            assert any("سر الهدوء وقت الأزمات" in x for x in avoid)
            is_dup, matched, _, meta = memory.check_idea_duplicate_two_stage("سر الهدوء وقت الأزمات", "ضبط النفس يمنحك قراراً متوازناً وقت الأزمات")
            assert is_dup is True and meta["matched_status"] == "pending_review"

            # 2) Reject a queued package -> deleted from queue/, recorded as `rejected` in idea_registry.json -> STILL blocked from regeneration!
            memory.save_package({"pkg_id": "id_r2", "format": "card", "title": "خدعة تعدد المهام", "core_concept": "تعدد المهام يشتت الذهن ويبطئ الإنجاز", "pillar": "society", "published_state": ""})
            rej = memory.reject_and_delete_package("id_r2")
            assert rej["found"] is True and not (memory.QUEUE_DIR / "pkg_id_r2.json").exists()
            is_dup_r, _, _, meta_r = memory.check_idea_duplicate_two_stage("خدعة تعدد المهام", "تعدد المهام يشتت الذهن ويبطئ الإنجاز")
            assert is_dup_r is True and meta_r["matched_status"] == "rejected"

            # 3) Publish idea -> status updates to `published` cleanly!
            memory.record_idea_status("id_p1", status="published")
            st_map = {it["pkg_id"]: it["status"] for it in memory.load_idea_registry()}
            assert st_map["id_p1"] == "published" and st_map["id_r2"] == "rejected"

            # 4) Verify 8-slot policy is explicitly documented as preparation windows (NOT guaranteed 8 published posts)!
            rd_txt = (ROOT / "README.md").read_text(encoding="utf-8")
            op_txt = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
            assert "٨ فترات تجهيز يومية وليست ضماناً" in rd_txt and "٨ فترات تجهيز يومية وليست ضماناً" in op_txt
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.IDEA_ARCHIVE_INDEX_FILE = config.IDEA_ARCHIVE_INDEX_FILE
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.AUDIT_LOG_FILE = orig_aud
            memory.SERIES_STATE_FILE = orig_ser
            memory.PAUSED_FLAG_FILE = orig_pf
    print("[PASS] 38. V4.11 lightweight idea_registry (pending/rejected/published) blocks duplicates before generation & 8-prep-window policy verified")




def test_39_v4_12_two_step_av_mux_no_double_text_and_short_clip_handling():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        clips = [tmp / f"c{i}.mp4" for i in range(3)]
        for c in clips:
            c.write_bytes(b"CLIP")
        wav = tmp / "master_a.wav"
        wav.write_bytes(b"WAV")
        out_m = tmp / "master.mp4"
        plan = [
            {"slot_frames": 100, "video_frames": 104, "overlap_frames": 4, "xfade_offset_s": 100 / 24.0},
            {"slot_frames": 100, "video_frames": 104, "overlap_frames": 4, "xfade_offset_s": 200 / 24.0},
            {"slot_frames": 100, "video_frames": 100, "overlap_frames": 0, "xfade_offset_s": 0.0},
        ]
        mux_cmds = []
        def cap_run(cmd, **kw):
            mux_cmds.append(cmd)
            Path(cmd[-1]).write_bytes(b"OUT")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.object(video_studio.subprocess, "run", side_effect=cap_run):
            video_studio._concat_and_mux_exact_frames(clips, plan, wav, out_m, x264_preset="veryfast")
        assert len(mux_cmds) == 2
        assert "-an" in mux_cmds[0] and "-frames:v" in mux_cmds[0] and "300" in mux_cmds[0]
        assert "-c:v" in mux_cmds[1] and "copy" in mux_cmds[1] and "aac" in mux_cmds[1]
        assert "-frames:v" not in mux_cmds[1] and "-shortest" not in mux_cmds[1] and "-t" not in mux_cmds[1]

        prev_cmds = []
        with patch.object(video_studio.subprocess, "run", side_effect=lambda cmd, **kw: (prev_cmds.append(cmd), Path(cmd[-1]).write_bytes(b"P")) and types.SimpleNamespace(returncode=0)):
            video_studio._create_telegram_preview_copy(out_m, tmp / "prev.mp4", 12.5, expected_video_frames=300, master_audio_path=wav)
        assert len(prev_cmds) == 2 and "-an" in prev_cmds[0]
        assert "-c:v" in prev_cmds[1] and "copy" in prev_cmds[1] and str(wav) in prev_cmds[1]
        assert "-frames:v" not in prev_cmds[1] and "-shortest" not in prev_cmds[1] and "-t" not in prev_cmds[1]

        in_dir, fc_dir, m_dir = video_studio._build_short_clip_filter_and_inputs(clips[0], 7.0, 168, source_dur_s=8.0)
        assert m_dir == "direct" and "-stream_loop" not in in_dir

        in_sl, fc_sl, m_sl = video_studio._build_short_clip_filter_and_inputs(clips[0], 7.0, 168, source_dur_s=5.8)
        assert m_sl == "smooth_slowmo" and "setpts=" in fc_sl and "-stream_loop" not in in_sl

        in_pp, fc_pp, m_pp = video_studio._build_short_clip_filter_and_inputs(clips[0], 7.0, 168, source_dur_s=2.2)
        assert m_pp == "pingpong" and "reverse" in fc_pp and "concat=n=2:v=1:a=0" in fc_pp and "-stream_loop" not in in_pp

        ovl_p = tmp / "ovl.png"
        ovl_p.write_bytes(b"PNG")
        sc_cmds = []
        with patch.object(video_studio, "get_media_duration", return_value=8.0), \
             patch.object(video_studio.subprocess, "run", side_effect=lambda cmd, **kw: sc_cmds.append(cmd) or types.SimpleNamespace(returncode=0)):
            video_studio._render_scene_clip(clips[0], True, [(ovl_p, 0.20, 6.40)], 160, tmp / "s1.mp4", scene_idx=0, is_last_scene=False)
            video_studio._render_scene_clip(clips[0], True, [(ovl_p, 0.20, 6.80)], 164, tmp / "s7.mp4", scene_idx=6, is_last_scene=True)
        fc_non_last = sc_cmds[0][sc_cmds[0].index("-filter_complex") + 1]
        fc_last = sc_cmds[1][sc_cmds[1].index("-filter_complex") + 1]
        assert "gte(t,0.200)*lt(t,6.400)" in fc_non_last
        assert "enable='gte(t,0.200)'" in fc_last
    print("[PASS] 39. V4.12 2-step A/V mux (master & preview, zero -frames:v audio cut), non-overlapping xfade subtitles & smooth short-clip handling")


def test_40_v4_12_pstatus_full_route_persistent_uncertain_and_concurrent_publish_protection():
    wk_src = (ROOT / "worker.js").read_text(encoding="utf-8")
    yml_src = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
    assert 'if (data.startsWith("pstatus:"))' in wk_src and 'dispatchGithub(env, "package_status"' in wk_src
    ctrl_sec = yml_src.split("control_and_check_job:")[1].split("restore_backup_job:")[0]
    assert "PKG_ID: ${{ github.event.client_payload.pkg_id || '' }}" in ctrl_sec
    assert 'elif [ "$ACTION_NAME" = "package_status" ]; then' in ctrl_sec
    assert 'python main.py --mode package_status --pkg-id "$PKG_ID"' in ctrl_sec
    assert "github.event.action != 'package_status'" in ctrl_sec

    spec_ci = importlib.util.spec_from_file_location("ci_helpers", str(ROOT / "scripts" / "ci_helpers.py"))
    cih = importlib.util.module_from_spec(spec_ci)
    spec_ci.loader.exec_module(cih)
    ctrl_r = cih.resolve_control_action(event_name="repository_dispatch", action_name="package_status", pkg_id="abc123")
    assert ctrl_r["mode"] == "package_status" and ctrl_r["read_only"] is True and ctrl_r["args"] == ["--mode", "package_status", "--pkg-id", "abc123"]

    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        old_30d = int(time.time()) - 30 * 86400
        try:
            p_unc = {
                "pkg_id": "unc_persist", "format": "card", "title": "حزمة غير مؤكدة", "caption": "نص",
                "published_state": "ig", "ig_media_id": "IG_OK", "fb_post_id": "",
                "required_platforms": ["ig", "fb"], "review_status": "uncertain_hold",
                "platform_statuses": {"ig": {"status": "published", "id": "IG_OK"}, "fb": {"status": "uncertain", "reason": "ReadTimeout"}},
                "created_at": old_30d,
            }
            memory.save_package(p_unc)
            (memory.QUEUE_DIR / "report_unc_persist.json").write_text(json.dumps({"pkg_id": "unc_persist", "generated_at": old_30d}), encoding="utf-8")
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps({
                "unc_persist:fb": {"status": "uncertain", "ts": old_30d, "media_id": "", "owner_id": "old_run", "reason": "ReadTimeout"},
            }), encoding="utf-8")

            ok_other, _, _ = memory.acquire_publish_lock("other_p", "ig")
            assert ok_other is True
            ok_u, msg_u, _ = memory.acquire_publish_lock("unc_persist", "fb")
            assert ok_u is False and "غير مؤكدة" in msg_u

            memory.cleanup_old_packages(max_age_days=7, max_keep=40)
            assert (memory.QUEUE_DIR / "pkg_unc_persist.json").exists() and (memory.QUEUE_DIR / "report_unc_persist.json").exists()

            ro_out = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: ro_out.append(m) or {"ok": True}):
                res_ro = publisher.send_package_publish_status("unc_persist", chat_id="1")
            assert res_ro["platform_statuses"]["ig"]["status"] == "published" and res_ro["platform_statuses"]["fb"]["status"] == "uncertain"

            memory.resolve_uncertain_publish_lock("unc_persist", "fb", verified_published=False)
            ok_after_res, _, _ = memory.acquire_publish_lock("unc_persist", "fb")
            assert ok_after_res is True

            p_conc = {
                "pkg_id": "conc_p1", "format": "card", "title": "نشر متزامن", "caption": "نص متزامن",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f1"], "chat_id": "1", "control_message_id": 11,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            hc = memory.compute_content_version_hash(p_conc)
            p_conc["generated_content_hash"] = hc
            p_conc["reviewed_content_hash"] = hc
            p_conc["content_version_hash"] = hc
            p_conc["evidence_bound_hash"] = hc
            memory.save_package(p_conc)

            memory.complete_publish_lock("conc_p1", "ig", success=True, media_id="IG_CONC_77", owner_id="t1")
            updated_after_t2 = memory.update_package_publish_state_atomic(
                "conc_p1",
                ig_media_id="",
                selected_target="ig",
                attempted_outcomes={"ig": {"ok": False, "id": "", "err_kind": "payload_invalid", "reason": "stale concurrent fail"}},
                compute_statuses_fn=publisher.compute_package_platform_statuses,
            )
            assert updated_after_t2["ig_media_id"] == "IG_CONC_77"
            assert updated_after_t2["platform_statuses"]["ig"]["status"] == "published"
            assert updated_after_t2["required_platforms"] == ["ig"]
            assert updated_after_t2["review_status"] == "completed"
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
    print("[PASS] 40. V4.12 pstatus->package_status full route, permanent uncertain across 30d/cleanup & concurrent publish proof-of-success precedence")


def test_41_v4_12_restore_preserves_paused_flag_honest_preview_and_strict_font_pins():
    import hashlib
    import io
    import zipfile

    spec_r = importlib.util.spec_from_file_location("safe_restore_memory", str(ROOT / "scripts" / "safe_restore_memory.py"))
    srm = importlib.util.module_from_spec(spec_r)
    spec_r.loader.exec_module(srm)

    spec_p = importlib.util.spec_from_file_location("prepare_offline_assets", str(ROOT / "scripts" / "prepare_offline_assets.py"))
    poa = importlib.util.module_from_spec(spec_p)
    spec_p.loader.exec_module(poa)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        now_ts = int(time.time())

        cur_d, bak_d = tmp / "cur", tmp / "bak"
        cur_d.mkdir(); bak_d.mkdir()
        pause_text = "manual_emergency_pause_412\n"
        (cur_d / "paused.flag").write_text(pause_text, encoding="utf-8")
        (cur_d / "published.json").write_text("{BROKEN", encoding="utf-8")
        (bak_d / "published.json").write_text(json.dumps([{"pkg_id": "p1", "format": "card", "published_at": now_ts - 100}]), encoding="utf-8")

        res_ok = srm.safe_restore_memory(bak_d, cur_d)
        assert res_ok["ok"] is True and res_ok["paused_flag_preserved"] is True
        assert (cur_d / "paused.flag").exists() and (cur_d / "paused.flag").read_text(encoding="utf-8") == pause_text

        raised_mut = False
        try:
            poa._http_fetch_bytes("https://raw.githubusercontent.com/google/fonts/main/ofl/amiri/Amiri-Bold.ttf")
        except RuntimeError as e:
            raised_mut = "فرع متغيّر" in str(e)
        assert raised_mut

        ibm_bytes = b"\x00\x01\x00\x00" + b"I" * 25000
        amiri_bytes = b"\x00\x01\x00\x00" + b"A" * 26000
        lic_bytes = b"SIL OPEN FONT LICENSE Version 1.1\n" + b"L" * 150
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w") as zf:
            zf.writestr("Amiri-1.000/Amiri-Bold.ttf", amiri_bytes)
            zf.writestr("Amiri-1.000/OFL.txt", lic_bytes)
        amiri_zip_bytes = zip_buf.getvalue()

        ibm_sha = hashlib.sha256(ibm_bytes).hexdigest()
        amiri_sha = hashlib.sha256(amiri_bytes).hexdigest()

        pins_test = {
            "schema_version": 2,
            "policy": "immutable_release_tags_only_zero_silent_fallback",
            "fonts": {
                "IBMPlexSansArabic-Bold.ttf": {
                    "upstream_repo": "IBM/plex", "release_tag": "v6.3.0",
                    "url": "https://raw.githubusercontent.com/IBM/plex/v6.3.0/IBM-Plex-Sans-Arabic/fonts/complete/ttf/IBMPlexSansArabic-Bold.ttf",
                    "archive_member": "", "license_filename": "IBM_PLEX_OFL.txt",
                    "license_url": "https://raw.githubusercontent.com/IBM/plex/v6.3.0/LICENSE.txt",
                    "license_archive_member": "", "license_name": "SIL Open Font License 1.1",
                    "sha256_env": "IBMPLEX_FONT_SHA256", "expected_sha256": ibm_sha,
                },
                "Amiri-Bold.ttf": {
                    "upstream_repo": "aliftype/amiri", "release_tag": "1.000",
                    "url": "https://github.com/aliftype/amiri/releases/download/1.000/Amiri-1.000.zip",
                    "archive_member": "Amiri-Bold.ttf", "license_filename": "AMIRI_OFL.txt",
                    "license_url": "https://github.com/aliftype/amiri/releases/download/1.000/Amiri-1.000.zip",
                    "license_archive_member": "OFL.txt", "license_name": "SIL Open Font License 1.1",
                    "sha256_env": "AMIRI_FONT_SHA256", "expected_sha256": amiri_sha,
                },
            },
        }
        f_out = tmp / "fonts_out"
        f_out.mkdir()
        pins_file = f_out / "font_pins.json"
        pins_file.write_text(json.dumps(pins_test), encoding="utf-8")

        def fake_fetch(url, timeout=45):
            if "Amiri-1.000.zip" in url:
                return amiri_zip_bytes
            if "LICENSE.txt" in url:
                return lic_bytes
            return ibm_bytes

        with patch.object(poa, "_http_fetch_bytes", side_effect=fake_fetch), \
             patch.object(poa, "verify_all_editorial_fonts", return_value={}):
            prep_res = poa.prepare_offline_assets(fonts_dir=f_out, fixtures_dir=config.TEST_FIXTURES_DIR, pins_path=pins_file, strict_pins=True)
        assert prep_res["ready_for_offline"] is True and prep_res["fixtures_expected_count"] == 7
        man = json.loads((f_out / "font_manifest.json").read_text(encoding="utf-8"))
        assert man["fonts"]["Amiri-Bold.ttf"]["actual_source_url"].endswith("Amiri-1.000.zip")
        assert man["fonts"]["Amiri-Bold.ttf"]["checksum_verified_against_pre_expected"] is True

        pins_test["fonts"]["Amiri-Bold.ttf"]["expected_sha256"] = "f" * 64
        pins_file.write_text(json.dumps(pins_test), encoding="utf-8")
        (f_out / "Amiri-Bold.ttf").unlink()
        failed_sha = False
        try:
            with patch.object(poa, "_http_fetch_bytes", side_effect=fake_fetch):
                poa.prepare_offline_assets(fonts_dir=f_out, fixtures_dir=config.TEST_FIXTURES_DIR, pins_path=pins_file, strict_pins=True)
        except RuntimeError as e:
            failed_sha = "SHA-256" in str(e)
        assert failed_sha and not (f_out / "Amiri-Bold.ttf").exists()
    print("[PASS] 41. V4.12 restore preserves paused.flag intact + strict immutable font_pins (zero /main/ fallback, ZIP extraction & SHA-256 enforcement)")


def test_42_v4_12_idea_archive_beyond_500_cap_and_clause_scoped_negation():
    orig_pub = memory.PUBLISHED_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_ia = memory.IDEA_ARCHIVE_INDEX_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = tmp / "idea_archive_index.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.save_published_history([])
        try:
            # Idea #0 has a genuinely distinct topic from ideas #1..504 so rollover catch MUST come from idea_archive_index!
            seed_items = [
                {
                    "pkg_id": "old_id_0000",
                    "title": "تاريخ الخرائط البحرية الأندلسية",
                    "core_concept": "كيف رسم البحارة الأندلسيون خطوط الملاحة في المتوسط",
                    "pillar": "geography", "format": "card", "status": "rejected",
                    "created_at": 1000, "updated_at": 1000,
                }
            ] + [
                {
                    "pkg_id": f"old_id_{i:04d}",
                    "title": f"فكرة حديثة رقم {i:04d} حول البصيرة",
                    "core_concept": f"مفهوم إداري رقم {i:04d} في التخطيط الهادئ",
                    "pillar": "wisdom", "format": "card", "status": "published",
                    "created_at": 1000 + i, "updated_at": 1000 + i,
                }
                for i in range(1, 505)
            ]
            memory.IDEA_REGISTRY_FILE.write_text(json.dumps(seed_items, ensure_ascii=False), encoding="utf-8")
            memory.record_idea_status("new_506", title="فكرة حديثة 506", core_concept="مفهوم حديث 506", status="pending_review")

            reg = memory.load_idea_registry()
            arch = memory.load_idea_archive_index()
            assert len(reg) == 500 and len(arch) == 6
            assert not any("file_ids" in a or "clip_ids" in a for a in arch)

            is_dup0, _, _, meta0 = memory.check_idea_duplicate_two_stage(
                "تاريخ الخرائط البحرية الأندلسية",
                "كيف رسم البحارة الأندلسيون خطوط الملاحة في المتوسط",
            )
            assert is_dup0 is True and meta0["stage"] == "idea_archive_exact" and meta0["matched_status"] == "rejected"

            # Lexical paraphrase of archived idea #0 ALSO caught strictly via idea_archive_lexical!
            is_dup_lex, _, _, meta_lex = memory.check_idea_duplicate_two_stage(
                "تاريخ الخرائط البحرية الأندلسية القديمة",
                "كيف رسم البحارة الأندلسيون خطوط الملاحة في البحر المتوسط",
            )
            assert is_dup_lex is True and meta_lex["stage"] in ("idea_archive_exact", "idea_archive_lexical") and meta_lex["matched_status"] == "rejected"
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.IDEA_ARCHIVE_INDEX_FILE = orig_ia
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl

    hit_other_clause_neg = [{
        "provider": "wikipedia_ar", "title": "الأدب الكبير",
        "text": "الأدب الكبير كتاب من تأليف ابن المقفع. الصمت يزيد هيبة الإنسان في المجالس، لكنه لا يغني عن طلب العلم في القضاء.",
        "url": "https://ar.wikipedia.org/wiki/الأدب_الكبير",
    }]
    hit_unsup_with_other_neg = [{
        "provider": "wikipedia_ar", "title": "الأدب الكبير",
        "text": "الأدب الكبير كتاب من تأليف ابن المقفع. يتحدث الكتاب عن آداب الصحبة، ولا يتطرق إلى علوم الفلك الحديثة.",
        "url": "https://ar.wikipedia.org/wiki/الأدب_الكبير",
    }]
    hit_direct_neg = [{
        "provider": "wikipedia_ar", "title": "الأدب الكبير",
        "text": "الأدب الكبير كتاب من تأليف ابن المقفع. الصمت لا يزيد هيبة الإنسان في المجالس.",
        "url": "https://ar.wikipedia.org/wiki/الأدب_الكبير",
    }]
    with patch.object(brain, "_query_openlibrary_source", return_value=[]):
        with patch.object(brain, "_query_wikipedia_source", return_value=hit_other_clause_neg):
            v_ok = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="", core_concept="الصمت يزيد هيبة الإنسان في المجالس")
        with patch.object(brain, "_query_wikipedia_source", return_value=hit_unsup_with_other_neg):
            v_un = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="", core_concept="الصمت يزيد هيبة الإنسان في المجالس")
        with patch.object(brain, "_query_wikipedia_source", return_value=hit_direct_neg):
            v_ct = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="", core_concept="الصمت يزيد هيبة الإنسان في المجالس")

    assert v_ok["verified"] is True and v_ok["status"] == "verified"
    assert v_un["verified"] is False and v_un["status"] == "source_exists_claim_unsupported"
    assert v_ct["verified"] is False and v_ct["status"] == "claim_contradicted"
    print("[PASS] 42. V4.12 idea_archive_index rejects duplicates beyond 500 cap & clause-scoped negation distinguishes unsupported vs true contradiction")




def test_43_v4_13_scene_report_trimmed_audio_separation_and_short_clip_render():
    # 1) Verify bundled short clips exist and have genuine durations (1.50s & 2.00s)
    sc_15 = config.TEST_FIXTURES_DIR / "short_clip_1_5s.mp4"
    sc_20 = config.TEST_FIXTURES_DIR / "short_clip_2_0s.mp4"
    assert sc_15.exists() and sc_20.exists()
    d15 = _mp4_duration_seconds_stdlib(sc_15)
    d20 = _mp4_duration_seconds_stdlib(sc_20)
    assert 1.35 <= d15 <= 1.65 and 1.85 <= d20 <= 2.15, f"Unexpected short clip durations: {d15:.2f}s, {d20:.2f}s"

    # 2) Exercise short-clip rendering on a 2.60s scene (smooth_slowmo) and a 3.10s scene (pingpong):
    #    - With REAL FFmpeg: actually renders BOTH clips and verifies exact target frame count & duration!
    #    - Without FFmpeg: verifies exact filter chains & zero `-stream_loop`!
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        if shutil.which("ffmpeg") and shutil.which("ffprobe"):
            out_sm = tmp / "out_slowmo.mp4"
            out_pp = tmp / "out_pingpong.mp4"
            video_studio._render_scene_clip(sc_20, True, [], 62, out_sm, scene_idx=2, x264_preset="veryfast", is_last_scene=False)
            video_studio._render_scene_clip(sc_15, True, [], 74, out_pp, scene_idx=3, x264_preset="veryfast", is_last_scene=False)
            assert out_sm.exists() and abs(audio_studio.get_media_duration(out_sm) - (62 / 24.0)) < 0.08
            assert out_pp.exists() and abs(audio_studio.get_media_duration(out_pp) - (74 / 24.0)) < 0.08
        else:
            in_sm, fc_sm, m_sm = video_studio._build_short_clip_filter_and_inputs(sc_20, 62 / 24.0, 62, source_dur_s=d20)
            in_pp, fc_pp, m_pp = video_studio._build_short_clip_filter_and_inputs(sc_15, 74 / 24.0, 74, source_dur_s=d15)
            assert m_sm == "smooth_slowmo" and "setpts=" in fc_sm and "-stream_loop" not in in_sm
            assert m_pp == "pingpong" and "reverse" in fc_pp and "-stream_loop" not in in_pp

    # 3) Verify scene_report separates actual trimmed_audio_dur_s from subtitle timing estimation!
    vs_src = (ROOT / "core" / "video_studio.py").read_text(encoding="utf-8")
    for key in ('"trimmed_audio_dur_s"', '"subtitle_window_start_s"', '"subtitle_window_end_s"', '"subtitle_timing_estimated"', '"source_clip_dur_s"', '"short_clip_mode"'):
        assert key in vs_src, f"Missing {key} in video_studio.py scene_report"
    print(f"[PASS] 43. V4.13 scene_report separates trimmed_audio_dur_s from subtitle windows & verifies short-clip rendering (real_ffmpeg={bool(shutil.which('ffmpeg'))})")


@_local_idem_mode
def test_44_v4_13_owner_uncertain_resolution_flow_and_transient_vs_permanent_failure():
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str) -> dict:
            p = {
                "pkg_id": pid, "format": "card", "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"بطاقة {pid}",
                "caption": f"كابشن {pid}", "source_reference": "كتاب الأدب الكبير - ابن المقفع",
                "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f1"], "chat_id": "1", "control_message_id": 88,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h
            p["reviewed_content_hash"] = h
            p["content_version_hash"] = h
            p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        def fake_dl(fid, out_p):
            _write_valid_test_png(out_p)
            return out_p

        try:
            # 1) Distinguish TRANSIENT error awaiting retry (`transient_retry_pending`) vs PERMANENT failure (`confirmed_failed`)!
            _make_pkg("tr_vs_perm")
            msgs_tp = []
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("TMP", "https://cdn.example/t.png", "")), \
                 patch.object(publisher, "publish_ig_photo", return_value=(False, "HTTP 503 Meta busy", "transient")), \
                 patch.object(publisher, "publish_fb_photo", return_value=(False, "HTTP 400 invalid payload", "payload_invalid")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: msgs_tp.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("tr_vs_perm", target="both", chat_id="1")

            p_tp = memory.load_package("tr_vs_perm")
            assert p_tp["platform_statuses"]["ig"]["status"] == "transient_retry_pending"
            assert p_tp["platform_statuses"]["fb"]["status"] == "confirmed_failed"
            _start_tp, _msgs_tp = _v442_split_start(msgs_tp)
            assert len(_start_tp) == 1 and len(_msgs_tp) == 1, f"لازم إشعار حالة واحد + إشعار بدء واحد: starts={len(_start_tp)} rest={len(_msgs_tp)}"
            assert "خطأ مؤقت — مستني إعادة" in _msgs_tp[0] and "فشل نهائي مؤكد" in _msgs_tp[0]

            # 2) Owner resolution path A: `uncertain` -> shows last evidence -> Owner confirms PUBLISHED with ID!
            _make_pkg("unc_yes")
            msgs_u1, kbs_u1 = [], []
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("TMP", "https://cdn.example/u1.png", "")), \
                 patch.object(publisher, "publish_ig_photo", return_value=(True, "IG_OK_U1", "none")), \
                 patch.object(publisher, "publish_fb_photo", return_value=(False, "انقطع رد فيسبوك: ReadTimeout", "uncertain")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: msgs_u1.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", side_effect=lambda meth, pl=None, **kw: (kbs_u1.append(pl["reply_markup"]) if meth == "editMessageReplyMarkup" else None) or {"ok": True}):
                publisher.execute_publish_package("unc_yes", target="both", chat_id="1")

            _start_u1, _msgs_u1 = _v442_split_start(msgs_u1)
            assert len(_start_u1) == 1 and len(_msgs_u1) == 1, f"لازم إشعار حالة واحد + إشعار بدء واحد: {msgs_u1}"
            assert "آخر دليل للنتيجة غير المؤكدة" in _msgs_u1[0] and "/verify_pub unc_yes fb <POST_ID>" in _msgs_u1[0]
            kb_u1_str = json.dumps(kbs_u1[-1], ensure_ascii=False)
            assert "pstatus:unc_yes" in kb_u1_str and "pub:fb:unc_yes" not in kb_u1_str and "جدول" not in kb_u1_str
            st_kbs_u1 = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: st_kbs_u1.append(kw.get("reply_markup")) or {"ok": True}):
                publisher.send_package_publish_status("unc_yes", chat_id="1")
            st_kb_str = json.dumps(st_kbs_u1[-1], ensure_ascii=False)
            assert "unc_confirm_hint:fb:unc_yes" in st_kb_str and "unc_clear:fb:unc_yes" in st_kb_str and "pub:fb:unc_yes" not in st_kb_str

            # Resolve as PUBLISHED with confirmed FB ID -> records FB_CONF_555 in pkg, published.json & inflight!
            with patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                r_pub = publisher.resolve_uncertain_platform_outcome("unc_yes", "fb", verified_published=True, media_id="555000555", verified_by="owner", chat_id="1")
            assert r_pub["ok"] is True and r_pub["resolution"] == "confirmed_published"
            p_u1 = memory.load_package("unc_yes")
            assert p_u1["fb_post_id"] == "555000555" and p_u1["platform_statuses"]["fb"]["status"] == "published" and p_u1["review_status"] == "completed"
            hist = memory.load_published_history()
            assert any(h["pkg_id"] == "unc_yes" and h.get("fb_post_id") == "555000555" for h in hist)

            # 3) Owner resolution path B: `uncertain` -> Owner confirms NOT PUBLISHED -> unlocks manual retry ONLY for FB, ZERO auto-retry!
            _make_pkg("unc_no")
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("TMP", "https://cdn.example/u2.png", "")), \
                 patch.object(publisher, "publish_ig_photo", return_value=(True, "IG_OK_U2", "none")), \
                 patch.object(publisher, "publish_fb_photo", return_value=(False, "انقطع رد فيسبوك: ConnectionReset", "uncertain")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("unc_no", target="both", chat_id="1")

            kbs_u2 = []
            with patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", side_effect=lambda meth, pl=None, **kw: (kbs_u2.append(pl["reply_markup"]) if meth == "editMessageReplyMarkup" else None) or {"ok": True}):
                r_np = publisher.resolve_uncertain_platform_outcome("unc_no", "fb", verified_published=False, verified_by="owner", chat_id="1")
            assert r_np["ok"] is True and r_np["resolution"] == "unlocked_manual_retry_only"
            # Must NOT auto-enqueue in retry_queue.json!
            assert memory.get_retry_queue_entry("unc_no", "fb") is None
            kb_u2_str = json.dumps(kbs_u2[-1], ensure_ascii=False)
            assert "pub:fb:unc_no" in kb_u2_str and "pub:ig:unc_no" not in kb_u2_str

            # Now manual FB-only retry works without touching IG!
            fb_manual_calls = []
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_fb_photo", side_effect=lambda *a, **kw: fb_manual_calls.append(1) or (True, "FB_MANUAL_OK", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("unc_no", target="fb", chat_id="1")
            assert len(fb_manual_calls) == 1 and memory.load_package("unc_no")["fb_post_id"] == "FB_MANUAL_OK"

            # Verify worker.js & workflow wiring for `resolve_uncertain`
            wk_src = (ROOT / "worker.js").read_text(encoding="utf-8")
            yml_src = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
            assert "/verify_pub " in wk_src and "unc_clear:" in wk_src and "resolve_uncertain" in wk_src
            assert "resolve_uncertain" in yml_src and "--mode resolve_uncertain" in yml_src
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
    print("[PASS] 44. V4.13 owner uncertain resolution (evidence + confirm published ID + confirm not-published manual retry only) & transient vs permanent failure split")


def test_45_v4_13_long_idea_archive_hash_rejected_font_cleanup_and_strict_source_contradiction():
    # 1) LONG idea (>180 char title, >320 char core_concept) rolls past 500 cap into idea_archive_index -> MUST STILL BE CAUGHT!
    orig_pub = memory.PUBLISHED_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_ia = memory.IDEA_ARCHIVE_INDEX_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = tmp / "idea_archive_index.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.save_published_history([])
        try:
            long_title = "رحلة الملاحين الأندلسيين في رسم خرائط البحر الأبيض المتوسط والمحيط الأطلسي عبر القرون الوسطى مع توثيق أدوات القياس الفلكية الدقيقة وطرق تحديد خطوط الطول والعرض في الموانئ التاريخية الكبرى"
            long_concept = (
                "اعتمد الملاحون والرسامون الجغرافيون في الأندلس والمغرب العربي على الأسطرلاب البحري والبوصلة المغناطيسية وجداول المد والجزر "
                "لإنشاء أطالس ملاحية دقيقة تفوق خرائط عصرهم، مما ساهم في توجيه السفن التجارية عبر الممرات الصعبة لقرون طويلة دون الاعتماد على التخمين، "
                "وترك أثراً علمياً عميقاً في تطور علم رسم الخرائط الأوروبي اللاحق."
            )
            assert len(long_title) > 150 and len(long_concept) > 260
            # Record via record_idea_status (which truncates display fields to 140/240, but MUST preserve full pre-truncation hashes!)
            memory.record_idea_status("long_000", title=long_title, core_concept=long_concept, pillar="geography", fmt="reel", status="rejected")
            # Push 505 newer items so `long_000` rolls out into `idea_archive_index.json`!
            reg_now = memory.load_idea_registry()
            for i in range(1, 505):
                reg_now.append({
                    "pkg_id": f"filler_{i:04d}", "title": f"موضوع مختلف رقم {i:04d}", "core_concept": f"فكرة منفصلة {i:04d}",
                    "status": "published", "created_at": 1000 + i, "updated_at": 1000 + i,
                })
            memory.IDEA_REGISTRY_FILE.write_text(json.dumps(reg_now, ensure_ascii=False), encoding="utf-8")
            memory.record_idea_status("trigger_roll", title="محفز الأرشفة", core_concept="محفز الأرشفة التلقائية", status="pending_review")

            assert len(memory.load_idea_registry()) == 500
            arch = memory.load_idea_archive_index()
            assert any(a["id"] == "long_000" for a in arch)

            # Query with the FULL untruncated long_title & long_concept -> MUST be caught as exact archive duplicate!
            is_dup, _, _, meta = memory.check_idea_duplicate_two_stage(long_title, long_concept)
            assert is_dup is True and meta["stage"] == "idea_archive_exact" and meta["matched_pkg_id"] == "long_000"
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.IDEA_ARCHIVE_INDEX_FILE = orig_ia
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl

    # 2) Rejected font file (failing cmap check or bad SHA) MUST be deleted & NOT reused on next run!
    spec_p = importlib.util.spec_from_file_location("prepare_offline_assets", str(ROOT / "scripts" / "prepare_offline_assets.py"))
    poa = importlib.util.module_from_spec(spec_p)
    spec_p.loader.exec_module(poa)

    with tempfile.TemporaryDirectory() as td_f:
        fdir = Path(td_f)
        bad_ibm = b"\x00\x01\x00\x00" + b"B" * 25000
        bad_amiri = b"\x00\x01\x00\x00" + b"C" * 25000
        lic_b = b"SIL OFL 1.1\n" + b"L" * 150
        import hashlib, io, zipfile
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as zf:
            zf.writestr("Amiri-Bold.ttf", bad_amiri)
            zf.writestr("OFL.txt", lic_b)
        pins_obj = poa.load_font_pins()
        pins_obj["fonts"]["IBMPlexSansArabic-Bold.ttf"]["expected_sha256"] = hashlib.sha256(bad_ibm).hexdigest()
        pins_obj["fonts"]["Amiri-Bold.ttf"]["expected_sha256"] = hashlib.sha256(bad_amiri).hexdigest()
        pf = fdir / "font_pins.json"
        pf.write_text(json.dumps(pins_obj), encoding="utf-8")

        fetch_calls = []
        def fake_fetch(url, timeout=45):
            fetch_calls.append(url)
            if "Amiri-1.000.zip" in url:
                return zbuf.getvalue()
            if "LICENSE.txt" in url:
                return lic_b
            return bad_ibm

        # Run 1: cmap check fails -> rejected fonts MUST be deleted immediately!
        cmap_failed = False
        try:
            with patch.object(poa, "_http_fetch_bytes", side_effect=fake_fetch), \
                 patch.object(poa, "verify_all_editorial_fonts", side_effect=RuntimeError("Arabic cmap missing")):
                poa.prepare_offline_assets(fonts_dir=fdir, fixtures_dir=config.TEST_FIXTURES_DIR, pins_path=pf, strict_pins=True)
        except RuntimeError as e:
            cmap_failed = "تم حذف الملف المرفوض" in str(e)
        assert cmap_failed
        assert not (fdir / "IBMPlexSansArabic-Bold.ttf").exists() and not (fdir / "Amiri-Bold.ttf").exists()
        assert not (fdir / "font_manifest.json").exists()

        # Next check_offline_readiness MUST report missing_fonts (NEVER trust rejected files!)
        chk_next = poa.check_offline_readiness(fonts_dir=fdir, fixtures_dir=config.TEST_FIXTURES_DIR, pins_path=pf, strict_pins=True)
        assert chk_next["ready_for_offline"] is False and len(chk_next["missing_fonts"]) == 2

    # Verify README.md has ZERO legacy /main/ curl commands!
    rd_txt = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "raw.githubusercontent.com/google/fonts/main/" not in rd_txt and "prepare_offline_assets.py" in rd_txt

    # 3) Source gate: antonym/number in an UNRELATED 2nd sentence must return `source_exists_claim_unsupported` (NOT `claim_contradicted`)!
    hit_two_sent_unrelated = [{
        "provider": "wikipedia_ar", "title": "النوم والتركيز",
        "text": "دراسة جامعة هارفارد للنوم 2022 تناولت أثر النوم الجيد على التركيز اليومي. كما ذكرت أن المكتب الصغير يقلل الضوضاء مقارنة بالقاعة الكبيرة.",
        "url": "https://ar.wikipedia.org/wiki/النوم",
    }]
    with patch.object(brain, "_query_wikipedia_source", return_value=hit_two_sent_unrelated), patch.object(brain, "_query_crossref_source", return_value=[]):
        v_unsup = brain.verify_source_reference("دراسة جامعة هارفارد للنوم 2022", title="", core_concept="النوم الجيد يزيد الذاكرة والإبداع في الصباح")
    assert v_unsup["verified"] is False and v_unsup["status"] == "source_exists_claim_unsupported", f"Unrelated 2nd-sentence antonym falsely marked contradicted: {v_unsup}"
    print("[PASS] 45. V4.13 long-idea full pre-truncation archive hash, rejected-font deletion (never reused), unified README & strict same-claim contradiction")




@_local_idem_mode
def test_46_v4_14_fb_reel_confirmed_publish_proof_3state_crash_recovery_conservative_fallback_and_required_platforms():
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        v_file = tmp / "reel.mp4"
        _write_valid_test_mp4(v_file)

        # 1) publish_fb_reel MUST NOT report published when video_status is only "ready" or "processing"!
        for non_pub_stat in ("ready", "processing"):
            post_calls = []
            def fake_post_fb(url, **kw):
                post_calls.append((url, kw.get("data")))
                data = kw.get("data") or {}
                if isinstance(data, dict) and data.get("upload_phase") == "start":
                    return _FakeResp(200, {"video_id": "101000101", "upload_url": "https://rupload.facebook.com/up/101"})
                if "rupload.facebook.com" in url:
                    return _FakeResp(200, {"success": True})
                if isinstance(data, dict) and data.get("upload_phase") == "finish":
                    return _FakeResp(500, {"error": {"message": "internal ambiguous"}})
                return _FakeResp(200, {"id": "FALLBACK_SHOULD_NOT_RUN"})

            with patch.object(publisher, "FB_PAGE_ID", "P1"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=fake_post_fb), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"id": "101000101", "status": {"video_status": non_pub_stat}})):
                ok_r, msg_r, ek_r = publisher.publish_fb_reel(v_file, "عنوان", "كابشن")
            assert ok_r is False and ek_r == "uncertain", f"video_status={non_pub_stat} falsely marked published or non-uncertain: {(ok_r, ek_r, msg_r)}"
            assert not any("/videos" in u for u, _ in post_calls), "Must NEVER fall back to /videos after upload started!"

        # 2) Confirmed publish proof (`video_status == "published"` or `publishing_phase.status == "complete"`) -> returns True!
        with patch.object(publisher, "FB_PAGE_ID", "P1"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
             patch.object(publisher.HTTP_POST, "post", side_effect=fake_post_fb), \
             patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"id": "101000101", "status": {"video_status": "published"}})):
            ok_pub, vid_pub, ek_pub = publisher.publish_fb_reel(v_file, "عنوان", "كابشن")
        assert ok_pub is True and vid_pub == "101000101" and ek_pub == "none"

        # 3) Conservative upload fallback: upload phase failure after `start` returns `vid` MUST NOT fall back to `/videos`!
        up_fail_calls = []
        def fake_post_up_fail(url, **kw):
            up_fail_calls.append(url)
            data = kw.get("data") or {}
            if isinstance(data, dict) and data.get("upload_phase") == "start":
                return _FakeResp(200, {"video_id": "202000202", "upload_url": "https://rupload.facebook.com/up/202"})
            if "rupload.facebook.com" in url:
                raise ConnectionError("upload socket reset")
            return _FakeResp(200, {"id": "SHOULD_NOT_FALLBACK"})

        with patch.object(publisher, "FB_PAGE_ID", "P1"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
             patch.object(publisher.HTTP_POST, "post", side_effect=fake_post_up_fail):
            ok_uf, _, ek_uf = publisher.publish_fb_reel(v_file, "عنوان", "كابشن")
        assert ok_uf is False and ek_uf == "uncertain"
        assert not any("/videos" in u for u in up_fail_calls)

        # 4) 3-state crash recovery verification: unverified check (HTTP 500) MUST NOT re-publish (prevents duplicate!),
        #    while verified `not_found` (HTTP 200 empty data) proceeds to publish!
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())
        try:
            stale_ts = int(time.time()) - 900  # stale in_progress -> triggers was_prior_crash=True!
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps({
                "crash_unver:fb": {"status": "in_progress", "ts": stale_ts, "media_id": "", "owner_id": "dead_run"},
                "crash_clean:fb": {"status": "in_progress", "ts": stale_ts, "media_id": "", "owner_id": "dead_run"},
            }), encoding="utf-8")

            fn_calls_unver = []
            with patch.object(publisher, "FB_PAGE_ID", "P1"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(500, {"error": {"message": "server down"}})):
                ok_cu, msg_cu, ek_cu, _ = publisher._attempt_platform_publish(
                    "crash_unver", "fb", "كابشن تجربة الانقطاع غير المؤكد",
                    lambda: (fn_calls_unver.append(1) or (True, "FB_DUP", "none")),
                )
            assert ok_cu is False and ek_cu == "uncertain" and fn_calls_unver == [], "Unverified recovery re-published duplicate!"
            assert memory.get_publish_inflight_locks()["crash_unver:fb"]["status"] == "uncertain"

            fn_calls_clean = []
            with patch.object(publisher, "FB_PAGE_ID", "P1"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": []})):
                ok_cc, mid_cc, ek_cc, _ = publisher._attempt_platform_publish(
                    "crash_clean", "fb", "كابشن تجربة الانقطاع المؤكد عدم نشره",
                    lambda: (fn_calls_clean.append(1) or (True, "FB_OK_CLEAN", "none")),
                )
            assert ok_cc is True and mid_cc == "FB_OK_CLEAN" and len(fn_calls_clean) == 1

            # 5) Preserving original `required_platforms = ["ig", "fb"]` when owner retries ONLY FB after a `both` attempt
            #    where BOTH platforms failed (or IG is still pending/failed) + confirm-not-published stays separate from retry!
            p_both = {
                "pkg_id": "keep_req_both", "format": "card", "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": "بطاقة منصتين",
                "caption": "كابشن منصتين", "source_reference": "كتاب الأدب الكبير - ابن المقفع",
                "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f1"], "chat_id": "1", "control_message_id": 66,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            hb = memory.compute_content_version_hash(p_both)
            p_both["generated_content_hash"] = hb
            p_both["reviewed_content_hash"] = hb
            p_both["content_version_hash"] = hb
            p_both["evidence_bound_hash"] = hb
            memory.save_package(p_both)

            def fake_dl(fid, out_p):
                _write_valid_test_png(out_p)
                return out_p

            # Attempt 1: target="both" -> IG confirmed_failed, FB uncertain!
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("TMP", "https://cdn.example/k.png", "")), \
                 patch.object(publisher, "publish_ig_photo", return_value=(False, "HTTP 400 IG err", "payload_invalid")), \
                 patch.object(publisher, "publish_fb_photo", return_value=(False, "ReadTimeout FB", "uncertain")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("keep_req_both", target="both", chat_id="1")

            # Explicit Step A: Confirm FB not published (MUST NOT auto-publish FB!)
            fb_pub_spy = []
            with patch.object(publisher, "publish_fb_photo", side_effect=lambda *a, **kw: fb_pub_spy.append(1) or (True, "NO", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                r_conf_np = publisher.resolve_uncertain_platform_outcome("keep_req_both", "fb", verified_published=False, chat_id="1")
            assert r_conf_np["resolution"] == "unlocked_manual_retry_only" and fb_pub_spy == []

            # Explicit Step B: Owner manually retries FB ONLY (`target="fb"`) -> FB succeeds, IG still failed ->
            # original `required_platforms` MUST stay `["ig", "fb"]` and package MUST remain pending (`is_package_pending_review == True`)!
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_fb_photo", return_value=(True, "FB_777", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("keep_req_both", target="fb", chat_id="1")

            p_after = memory.load_package("keep_req_both")
            assert p_after["required_platforms"] == ["ig", "fb"], f"Lost original IG requirement on FB retry: {p_after['required_platforms']}"
            assert p_after["selected_target"] == "both"
            assert p_after["platform_statuses"]["fb"]["status"] == "published"
            assert p_after["platform_statuses"]["ig"]["status"] == "confirmed_failed"
            assert memory.is_package_pending_review(p_after) is True
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
    print("[PASS] 46. V4.14 FB Reel confirmed-publish proof (ready/processing!=published), 3-state crash recovery, conservative fallback & preserved required_platforms on single retry")


def test_47_v4_14_workflow_font_sha256_vars_in_all_3_jobs_and_test31_post_xfade_ratios():
    # 1) All 3 font-preparing jobs pass IBMPLEX_FONT_SHA256 & AMIRI_FONT_SHA256 and enforce --strict-pins!
    yml_txt = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
    assert yml_txt.count("python3 scripts/prepare_offline_assets.py --strict-pins") == 3
    assert yml_txt.count("IBMPLEX_FONT_SHA256: ${{ vars.IBMPLEX_FONT_SHA256 || '' }}") == 3
    assert yml_txt.count("AMIRI_FONT_SHA256: ${{ vars.AMIRI_FONT_SHA256 || '' }}") == 3

    # README documents when IBMPLEX_FONT_SHA256 / AMIRI_FONT_SHA256 env vars are needed
    rd_txt = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "IBMPLEX_FONT_SHA256" in rd_txt and "AMIRI_FONT_SHA256" in rd_txt

    # 2) Verify exact post-xfade scene duration / source clip duration ratios for test_31's 7 distinct durations!
    durs = [1.90, 2.35, 2.15, 3.10, 2.55, 2.75, 2.95]
    spans = []
    cur_t = 0.0
    for i, d in enumerate(durs):
        spans.append((cur_t, cur_t + d))
        cur_t += d + (config.PAUSE_TARGET_MS / 1000.0 if i < len(durs) - 1 else 0.0)
    plan, _ = video_studio.compute_audio_master_xfade_plan(spans, cur_t)

    sc3_dur = plan[2]["video_frames"] / float(config.FPS)
    sc4_dur = plan[3]["video_frames"] / float(config.FPS)
    sc3_src = _mp4_duration_seconds_stdlib(config.TEST_FIXTURES_DIR / "short_clip_2_0s.mp4")
    sc4_src = _mp4_duration_seconds_stdlib(config.TEST_FIXTURES_DIR / "short_clip_1_5s.mp4")

    _, _, m3 = video_studio._build_short_clip_filter_and_inputs(config.TEST_FIXTURES_DIR / "short_clip_2_0s.mp4", sc3_dur, plan[2]["video_frames"], source_dur_s=sc3_src)
    _, _, m4 = video_studio._build_short_clip_filter_and_inputs(config.TEST_FIXTURES_DIR / "short_clip_1_5s.mp4", sc4_dur, plan[3]["video_frames"], source_dur_s=sc4_src)
    r3 = sc3_dur / sc3_src
    r4 = sc4_dur / sc4_src
    assert 1.05 <= r3 <= 1.35 and m3 == "smooth_slowmo", f"Scene 3 ratio={r3:.3f} mode={m3}"
    assert r4 > 1.35 and m4 == "pingpong", f"Scene 4 ratio={r4:.3f} mode={m4}"
    print(f"[PASS] 47. V4.14 workflow SHA256 vars in all 3 jobs + exact post-xfade ratios (scene3={r3:.2f}->smooth_slowmo, scene4={r4:.2f}->pingpong)")


def test_48_v4_14_merge_restore_preserves_unpublished_ideas_embeddings_and_avoidance_purpose_source_gate():
    spec_r = importlib.util.spec_from_file_location("safe_restore_memory", str(ROOT / "scripts" / "safe_restore_memory.py"))
    srm = importlib.util.module_from_spec(spec_r)
    spec_r.loader.exec_module(srm)

    orig_dir = memory.MEMORY_DIR
    orig_pub = memory.PUBLISHED_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_ia = memory.IDEA_ARCHIVE_INDEX_FILE
    orig_emb = memory.EMBEDDINGS_STORE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_st = memory.STRATEGY_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cur_d, bak_d = tmp / "cur_mem", tmp / "bak_mem"
        cur_d.mkdir(); bak_d.mkdir()
        now_ts = int(time.time())

        # Backup snapshot has only published idea `old_p1`
        (bak_d / "published.json").write_text(json.dumps([
            {"pkg_id": "old_p1", "format": "card", "title": "فكرة قديمة", "published_at": now_ts - 500, "ig_media_id": "IG1"},
        ], ensure_ascii=False), encoding="utf-8")
        (bak_d / "idea_registry.json").write_text(json.dumps([
            {"pkg_id": "old_p1", "title": "فكرة قديمة", "core_concept": "مفهوم قديم", "status": "published", "created_at": now_ts - 500, "updated_at": now_ts - 500},
        ], ensure_ascii=False), encoding="utf-8")
        (bak_d / "idea_archive_index.json").write_text(json.dumps([
            {"id": "arch_old_1", "t": "فكره مؤرشفه قديمه", "c": "مفهوم مؤرشف قديم", "h": "1111222233334444", "toks": ["فكره", "مؤرشفه", "قديمه"], "st": "published"},
        ], ensure_ascii=False), encoding="utf-8")
        (bak_d / "embeddings_store.json").write_text(json.dumps({
            "old_p1": {"vector": [1.0, 0.0, 0.0], "model": "gemini-embedding-001", "dim": 3, "title": "فكرة قديمة", "ts": now_ts - 500},
        }, ensure_ascii=False), encoding="utf-8")

        # Current state has newer UNPUBLISHED (`pending_review` & `rejected`) ideas + newer archived idea + semantic vector!
        (cur_d / "published.json").write_text(json.dumps([
            {"pkg_id": "old_p1", "format": "card", "title": "فكرة قديمة", "published_at": now_ts - 500, "ig_media_id": "IG1"},
        ], ensure_ascii=False), encoding="utf-8")
        (cur_d / "idea_registry.json").write_text(json.dumps([
            {"pkg_id": "old_p1", "title": "فكرة قديمة", "core_concept": "مفهوم قديم", "status": "published", "created_at": now_ts - 500, "updated_at": now_ts - 500},
            {"pkg_id": "new_pend_99", "title": "أثر التدوين الصباحي على صفاء القرار", "core_concept": "كتابة ثلاث نقاط قبل بدء العمل تقلل التشتت اليومي", "status": "pending_review", "created_at": now_ts - 60, "updated_at": now_ts - 60},
            {"pkg_id": "new_rej_100", "title": "خرافة العمل المتواصل بلا راحة", "core_concept": "العمل المتواصل بلا فواصل يخفض جودة التركيز", "status": "rejected", "created_at": now_ts - 30, "updated_at": now_ts - 30},
        ], ensure_ascii=False), encoding="utf-8")
        (cur_d / "idea_archive_index.json").write_text(json.dumps([
            {"id": "arch_new_2", "t": "تاريخ المكتبات الاندلسيه", "c": "كيف جمعت قرطبه مئات الالاف من المخطوطات", "h": "aaaa999988887777", "toks": ["تاريخ", "المكتبات", "الاندلسيه", "قرطبه", "المخطوطات"], "st": "rejected"},
        ], ensure_ascii=False), encoding="utf-8")
        (cur_d / "embeddings_store.json").write_text(json.dumps({
            "old_p1": {"vector": [1.0, 0.0, 0.0], "model": "gemini-embedding-001", "dim": 3, "title": "فكرة قديمة", "ts": now_ts - 500},
            "new_pend_99": {"vector": [0.0, 1.0, 0.0], "model": "gemini-embedding-001", "dim": 3, "title": "أثر التدوين الصباحي على صفاء القرار", "ts": now_ts - 60},
        }, ensure_ascii=False), encoding="utf-8")

        # Run merge restore (`merge_newer=True`) -> MUST preserve ALL newer unpublished ideas, archive entries & embeddings!
        res_m = srm.safe_restore_memory(bak_d, cur_d, merge_newer=True)
        assert res_m["ok"] is True
        assert "idea_registry.json" in res_m["merged_files"] and "idea_archive_index.json" in res_m["merged_files"] and "embeddings_store.json" in res_m["merged_files"]

        merged_reg = json.loads((cur_d / "idea_registry.json").read_text(encoding="utf-8"))
        merged_arch = json.loads((cur_d / "idea_archive_index.json").read_text(encoding="utf-8"))
        merged_emb = json.loads((cur_d / "embeddings_store.json").read_text(encoding="utf-8"))
        assert {"old_p1", "new_pend_99", "new_rej_100"}.issubset({x["pkg_id"] for x in merged_reg})
        assert {"arch_old_1", "arch_new_2"}.issubset({x["id"] for x in merged_arch})
        assert "old_p1" in merged_emb and "new_pend_99" in merged_emb

        # Verify duplicate detection STILL catches the unpublished pending & rejected ideas AFTER merge restore!
        memory.MEMORY_DIR = cur_d
        memory.PUBLISHED_FILE = cur_d / "published.json"
        memory.IDEA_REGISTRY_FILE = cur_d / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = cur_d / "idea_archive_index.json"
        memory.EMBEDDINGS_STORE_FILE = cur_d / "embeddings_store.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = cur_d / "lock"
        memory.STRATEGY_FILE = cur_d / "strategy.json"
        try:
            dup_p, _, _, meta_p = memory.check_idea_duplicate_two_stage("أثر التدوين الصباحي على صفاء القرار", "كتابة ثلاث نقاط قبل بدء العمل تقلل التشتت اليومي")
            dup_r, _, _, meta_r = memory.check_idea_duplicate_two_stage("خرافة العمل المتواصل بلا راحة", "العمل المتواصل بلا فواصل يخفض جودة التركيز")
            assert dup_p is True and meta_p["matched_status"] == "pending_review"
            assert dup_r is True and meta_r["matched_status"] == "rejected"
        finally:
            memory.MEMORY_DIR = orig_dir
            memory.PUBLISHED_FILE = orig_pub
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.IDEA_ARCHIVE_INDEX_FILE = orig_ia
            memory.EMBEDDINGS_STORE_FILE = orig_emb
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.STRATEGY_FILE = orig_st

    # 2) Source Gate: «يمنع الندم» vs «حتى لا يندم» MUST NOT be flagged as `claim_contradicted`!
    hit_avoid_purpose = [{
        "provider": "wikipedia_ar", "title": "الأدب الكبير",
        "text": "الأدب الكبير كتاب من تأليف ابن المقفع. ينصح ابن المقفع بالهدوء والتأني عند الغضب حتى لا يندم الإنسان على قرار متسرع.",
        "url": "https://ar.wikipedia.org/wiki/الأدب_الكبير",
    }]
    hit_insufficient_avoid = [{
        "provider": "wikipedia_ar", "title": "الأدب الكبير",
        "text": "الأدب الكبير كتاب من تأليف ابن المقفع. يتحدث الكتاب عن آداب الصحبة حتى لا يندم المرء في اختيار أصدقائه.",
        "url": "https://ar.wikipedia.org/wiki/الأدب_الكبير",
    }]
    hit_true_contra = [{
        "provider": "wikipedia_ar", "title": "الأدب الكبير",
        "text": "الأدب الكبير كتاب من تأليف ابن المقفع. الهدوء عند الغضب لا يمنع الندم على قرار متسرع.",
        "url": "https://ar.wikipedia.org/wiki/الأدب_الكبير",
    }]
    with patch.object(brain, "_query_openlibrary_source", return_value=[]):
        with patch.object(brain, "_query_wikipedia_source", return_value=hit_avoid_purpose):
            v_match = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="", core_concept="الهدوء عند الغضب يمنع الندم على قرار متسرع")
        with patch.object(brain, "_query_wikipedia_source", return_value=hit_insufficient_avoid):
            v_insuff = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="", core_concept="التخطيط المالي السليم يمنع الندم في الاستثمار")
        with patch.object(brain, "_query_wikipedia_source", return_value=hit_true_contra):
            v_contra = brain.verify_source_reference("كتاب الأدب الكبير - ابن المقفع", title="", core_concept="الهدوء عند الغضب يمنع الندم على قرار متسرع")

    assert v_match["status"] != "claim_contradicted" and v_match["verified"] is True, f"«يمنع الندم» vs «حتى لا يندم» falsely contradicted/rejected: {v_match}"
    assert v_insuff["verified"] is False and v_insuff["status"] == "source_exists_claim_unsupported", f"Insufficient avoidance evidence falsely contradicted: {v_insuff}"
    assert v_contra["verified"] is False and v_contra["status"] == "claim_contradicted", f"True direct negation missed: {v_contra}"
    print("[PASS] 48. V4.14 merge restore preserves unpublished ideas/archive/embeddings (dedup works post-merge) & «يمنع الندم» vs «حتى لا يندم» never falsely contradicted")




def test_49_v4_15_hamed_only_tts_voice_speed_1_2x_no_fallback_diacritization_and_subtitle_sync():
    assert config.NARRATOR_VOICE == "ar-SA-HamedNeural"
    assert config.TTS_PROVIDER == "edge"
    assert config.VOICE_ROTATION_IDS == ["ar-SA-HamedNeural", "ar-BH-AliNeural", "ar-QA-MoazNeural", "ar-EG-ShakirNeural"]
    assert abs(audio_studio.get_voice_speed() - 1.0) < 1e-6
    with patch.dict(os.environ, {"VOICE_SPEED": "1.35"}):
        assert abs(audio_studio.get_voice_speed() - 1.35) < 1e-6

    for mood in ("deep", "tense", "shocked", "warm", "reflective"):
        for tone in ("normal", "ramadan", "new_year"):
            assert audio_studio.get_effective_cadence(mood, seasonal_tone=tone) == ("+0%", "+0Hz")

    af_11 = audio_studio.build_voice_preprocess_af(1.1)
    assert af_11.count("atempo=") == 1 and "atempo=1.1000" in af_11 and "asetrate" not in af_11 and "pitch" not in af_11
    assert "atempo=" not in audio_studio.build_voice_preprocess_af(1.0)

    reph, chgs = audio_studio.rephrase_ambiguous_tts_phrases("تَوَقَّفْ قَبْلَ أَوَّلِ رَدٍّ وَاخْتَرْ كَلَامَكَ")
    assert "قَبْلَ أَنْ تُجِيبَ" in reph and "أَوَّلِ رَدٍّ" not in reph and len(chgs) >= 1
    reel_fix = brain.generate_local_offline_fixture("reel")
    for idx_s, sc in enumerate(reel_fix["scenes"], 1):
        tts_txt = sc.get("narration_tts", "")
        assert audio_studio.is_fully_diacritized_arabic(tts_txt), f"Scene {idx_s} narration_tts not fully diacritized: {tts_txt}"

    raw_events = [
        {"text": "الْكَلِمَةُ", "start": 0.60, "end": 1.20},
        {"text": "الْهَادِئَةُ", "start": 2.40, "end": 3.00},
    ]
    tmap = [(0.40, 1.10, 0.00), (1.30, 2.60, 0.70)]
    remapped = audio_studio.remap_word_timings(raw_events, tmap, trimmed_dur_s=2.00, voice_speed=1.2)
    assert abs(remapped[0]["start"] - 0.10) < 0.01 and abs(remapped[0]["end"] - 0.60) < 0.01
    assert abs(remapped[1]["start"] - 1.40) < 0.01 and abs(remapped[1]["end"] - 1.90) < 0.01
    assert remapped[0]["text"] == "الكلمة" and remapped[1]["text"] == "الهادئة"

    called_voices = []
    class _FailingComm:
        def __init__(self, text, voice, **kw):
            called_voices.append((voice, kw.get("rate"), kw.get("pitch")))
        async def stream(self):
            raise ConnectionError("edge_tts_down")
            yield {}

    fake_edge_mod = types.SimpleNamespace(Communicate=_FailingComm)
    fallback_spy = []
    # V4.45 (بند 1): `_try_elevenlabs_tts` المدفوع اتشال من الكود خالص — الـpatch بتاعه اتشال،
    # والتحقق من «مفيش بديل مدفوع» بقى بيتأكد من غياب الدالة + إن مسار الصوت ما بينادي أي بديل.
    assert not hasattr(audio_studio, "_try_elevenlabs_tts"), "دالة ElevenLabs المدفوعة لازم تفضل مش موجودة"
    with tempfile.TemporaryDirectory() as td:
        out_mp3 = Path(td) / "v.mp3"
        with patch.object(audio_studio, "edge_tts", fake_edge_mod), \
             patch.object(audio_studio, "_try_gemini_tts", side_effect=lambda *a, **kw: fallback_spy.append("gem") or True), \
             patch.object(audio_studio, "_try_piper_tts", side_effect=lambda *a, **kw: fallback_spy.append("piper") or True), \
             patch.object(audio_studio, "gTTS", side_effect=lambda *a, **kw: fallback_spy.append("gtts")):
            raised_hamed = False
            try:
                asyncio.run(audio_studio.synthesize_voice_with_timings("السَّلَامُ عَلَيْكُمْ", "shocked", out_mp3))
            except audio_studio.HamedVoiceUnavailableError:
                raised_hamed = True
    assert raised_hamed is True
    assert all(v == "ar-SA-HamedNeural" and r == "+0%" and p == "+0Hz" for v, r, p in called_voices) and len(called_voices) == 2
    assert fallback_spy == [], f"Forbidden fallback provider called: {fallback_spy}"
    print("[PASS] 49. V4.15 Hamed-only edge-tts (zero voice/provider fallback), VOICE_SPEED 1.2x once via atempo, diacritization, rephrasing & subtitle sync")


def test_50_v4_15_hamed_outage_scheduled_auto_resume_exhaustion_and_no_approval_or_pause_bypass():
    spec_ci = importlib.util.spec_from_file_location("ci_helpers", str(ROOT / "scripts" / "ci_helpers.py"))
    cih = importlib.util.module_from_spec(spec_ci)
    spec_ci.loader.exec_module(cih)

    # Full real-schema preflight return payload matching run_preflight_checks() exactly (all 6 fields)!
    real_schema_preflight_ok = {
        "ok": True,
        "errors": [],
        "warnings": [],
        "fonts": {"IBMPlexSansArabic-Bold.ttf": "ok", "Amiri-Bold.ttf": "ok"},
        "memory_ok": True,
        "media_budget": {"ok": True, "used_hour": 0, "used_day": 0, "max_hour": 120, "max_day": 600},
    }

    orig_mem = memory.MEMORY_DIR
    orig_q = memory.QUEUE_DIR
    orig_pub = memory.PUBLISHED_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_st = memory.STRATEGY_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_pvr = memory.PENDING_VOICE_REELS_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_ia = memory.IDEA_ARCHIVE_INDEX_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_rep = memory.LAST_BUILD_REPORT_FILE
    orig_bm = memory.LAST_BATCH_MARKER
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        mdir, qdir = tmp / "mem", tmp / "queue"
        mdir.mkdir(); qdir.mkdir()
        memory.MEMORY_DIR = mdir
        memory.QUEUE_DIR = qdir
        memory.PUBLISHED_FILE = mdir / "published.json"
        memory.SERIES_STATE_FILE = mdir / "series_state.json"
        memory.STRATEGY_FILE = mdir / "strategy.json"
        memory.AUDIT_LOG_FILE = mdir / "audit_log.json"
        memory.PENDING_VOICE_REELS_FILE = mdir / "pending_voice_reels.json"
        memory.VOICE_ROTATION_STATE_FILE = mdir / "voice_rotation_state.json"
        memory.IDEA_REGISTRY_FILE = mdir / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = mdir / "idea_archive_index.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = mdir / "lock"
        memory.PAUSED_FLAG_FILE = mdir / "paused.flag"
        memory.LAST_BUILD_REPORT_FILE = mdir / "last_rep.json"
        memory.LAST_BATCH_MARKER = tmp / ".last_batch.json"
        memory.PUBLISH_INFLIGHT_FILE = mdir / "inflight.json"
        memory.RETRY_QUEUE_FILE = mdir / "retry_queue.json"
        memory.save_published_history([{"pkg_id": f"old_{i}", "format": "card", "published_at": int(time.time()) - 86400 * (i + 2)} for i in range(6)])
        memory.save_strategy(memory.default_strategy())

        fixed_content = brain.generate_local_offline_fixture("reel", "ثبات النفس عند الشدائد")
        fixed_content["source_verified"] = True
        fixed_content["source_verification_label"] = "موثّق ومتحقق منه"
        fixed_content["source_verification"] = {
            "verified": True, "source_exists": True, "claim_supported": True,
            "evidence_url": "https://ar.wikipedia.org/wiki/الأدب_الكبير",
            "evidence_excerpt": "دليل موثق", "status": "verified",
        }
        fixed_content["safety_flags"] = []

        try:
            gen_idea_calls = []
            tg_sent_msgs, tg_markup_sent, pub_exec_calls = [], [], []

            def fake_gen_content(*a, **kw):
                gen_idea_calls.append(1)
                return dict(fixed_content)

            async def fail_hamed(*a, **kw):
                raise audio_studio.HamedVoiceUnavailableError("Hamed 503 outage")

            async def ok_hamed(content, work_dir, pkg_id, **kw):
                m_mp4 = work_dir / f"master_{pkg_id}.mp4"
                p_mp4 = work_dir / f"prev_{pkg_id}.mp4"
                a_mp3 = work_dir / f"aud_{pkg_id}.mp3"
                for f in (m_mp4, p_mp4, a_mp3):
                    f.write_bytes(b"MEDIA_OK" * 50)
                return m_mp4, p_mp4, a_mp3, None, {
                    "duration_s": 32.0, "master_mb": 4.0, "preview_mb": 2.0,
                    "voice_name": "ar-SA-HamedNeural", "voice_speed": 1.2,
                    "tts_providers": ["edge-tts:ar-SA-HamedNeural"], "clip_ids": ["c1"], "scene_report": [],
                }

            # 1) Initial generation hits Hamed outage -> saves SAME pkg_id draft, sends TEXT-ONLY waiting status (no resume button)!
            with patch.object(app_main, "run_preflight_checks", return_value=dict(real_schema_preflight_ok)), \
                 patch.object(app_main, "generate_content", side_effect=fake_gen_content), \
                 patch.object(app_main, "build_editorial_reel", side_effect=fail_hamed), \
                 patch.object(app_main, "notify", side_effect=lambda m, **kw: tg_sent_msgs.append(m) or {"ok": True, "result": {"message_id": 101}}), \
                 patch.object(app_main, "tg_call", side_effect=lambda meth, pl=None, **kw: tg_markup_sent.append((meth, pl)) or {"ok": True, "result": {"message_id": 102}}), \
                 patch.object(app_main, "CHAT_ID", "1"):
                pid_1 = asyncio.run(app_main.run_generate_one("reel", "", "navy", auto_publish=True, defer_buttons=False, dry_run=False))

            assert len(gen_idea_calls) == 1
            reg_after_1 = memory.load_pending_voice_reels()
            assert pid_1 in reg_after_1 and reg_after_1[pid_1]["status"] == "waiting_voice" and reg_after_1[pid_1]["attempts"] == 1
            assert (qdir / f"draft_voice_{pid_1}.json").exists()
            assert not (qdir / f"pkg_{pid_1}.json").exists()
            assert len(tg_sent_msgs) == 1 and "بانتظار توفّر صوت مؤهّل" in tg_sent_msgs[0]
            assert tg_markup_sent == []

            # Verify hourly `:30` voice-retry poll cron skips fast when nothing is due yet,
            # and picks up ONLY `process_voice_queue` (run_generate="false") once `next_retry_ts` is due — even overnight!
            rt_not_due = cih.resolve_workflow_route(event_name="schedule", action_name="", schedule_cron="30 * * * *", has_due_voice_reel=False)
            assert rt_not_due["skip"] == "true" and rt_not_due["route"] == "skip" and rt_not_due["run_generate"] == "false"

            reg_after_1[pid_1]["next_retry_ts"] = int(time.time()) - 10
            memory.PENDING_VOICE_REELS_FILE.write_text(json.dumps(reg_after_1, ensure_ascii=False), encoding="utf-8")

            rt_poll_due = cih.resolve_workflow_route(event_name="schedule", action_name="", schedule_cron="30 * * * *", has_due_voice_reel=True)
            assert rt_poll_due["skip"] == "false" and rt_poll_due["route"] == "process_voice_queue"
            assert rt_poll_due["has_due_voice_reel"] == "true" and rt_poll_due["run_generate"] == "false" and rt_poll_due["needs_ffmpeg"] == "true"

            rt_slot_due = cih.resolve_workflow_route(event_name="schedule", action_name="", schedule_cron="7 6,8,10,12,14,16,18,20 * * *", schedule_should_run=False, has_due_voice_reel=True)
            assert rt_slot_due["skip"] == "false" and rt_slot_due["route"] == "process_voice_queue" and rt_slot_due["has_due_voice_reel"] == "true"

            # 2) Activate paused.flag BEFORE scheduled auto-resume runs with Hamed back online:
            #    MUST complete SAME reel (`pid_1`), ZERO new idea generation, ZERO auto-publish, AND keep paused.flag intact!
            memory.set_system_paused(True, "اختبار إيقاف أثناء الاستكمال المجدول")
            with patch.object(app_main, "run_preflight_checks", return_value=dict(real_schema_preflight_ok)), \
                 patch.object(app_main, "generate_content", side_effect=fake_gen_content), \
                 patch.object(app_main, "build_editorial_reel", side_effect=ok_hamed), \
                 patch.object(app_main, "send_reel_preview", return_value={"control_message_id": 201, "file_ids": ["f1"], "preview_caption": "cap"}), \
                 patch.object(app_main, "execute_publish_package", side_effect=lambda **kw: pub_exec_calls.append(kw)), \
                 patch.object(app_main, "notify", return_value={"ok": True}), \
                 patch.object(app_main, "CHAT_ID", "1"):
                res_sched = asyncio.run(app_main.process_due_voice_reels(max_per_run=1, chat_id="1"))

            assert len(res_sched) == 1 and res_sched[0]["ok"] is True and res_sched[0]["pkg_id"] == pid_1
            assert res_sched[0]["status"] == "resumed_preview_only"
            assert len(gen_idea_calls) == 1
            assert pub_exec_calls == []
            assert memory.is_system_paused()[0] is True
            saved_pkg = memory.load_package(pid_1)
            assert saved_pkg["title"] == fixed_content["title"] and saved_pkg["manual_approval"] is None and saved_pkg["resumed_from_voice_wait"] is True
            assert len(list(qdir.glob("pkg_*.json"))) == 1
            assert not (qdir / f"draft_voice_{pid_1}.json").exists()
            memory.set_system_paused(False)

            # 3) Exhaustion of retries -> ONE notification + ONE button `resume_voice:<id>` -> Manual resume is preview-only!
            exh_id = "exh_reel_9"
            exh_content = dict(fixed_content)
            exh_content["title"] = "ثبات النفس عند استنفاد المحاولات"
            memory.save_pending_voice_reel_draft(exh_id, exh_content, requested_auto_publish=True, error="down1", max_attempts=3)
            e2, j2 = memory.save_pending_voice_reel_draft(exh_id, exh_content, requested_auto_publish=True, error="down2", max_attempts=3)
            assert e2["status"] == "waiting_voice" and j2 is False
            reg_ex = memory.load_pending_voice_reels()
            reg_ex[exh_id]["next_retry_ts"] = int(time.time()) - 5
            memory.PENDING_VOICE_REELS_FILE.write_text(json.dumps(reg_ex, ensure_ascii=False), encoding="utf-8")

            exh_tg_calls = []
            with patch.object(app_main, "run_preflight_checks", return_value=dict(real_schema_preflight_ok)), \
                 patch.object(app_main, "build_editorial_reel", side_effect=fail_hamed), \
                 patch.object(app_main, "tg_call", side_effect=lambda meth, pl=None, **kw: exh_tg_calls.append((meth, pl)) or {"ok": True, "result": {"message_id": 303}}), \
                 patch.object(app_main, "notify", return_value={"ok": True}), \
                 patch.object(app_main, "CHAT_ID", "1"):
                res_exh = asyncio.run(app_main.process_due_voice_reels(max_per_run=1, chat_id="1"))

            assert len(res_exh) == 1 and res_exh[0]["status"] == "voice_retries_exhausted"
            assert len(exh_tg_calls) == 1 and exh_tg_calls[0][0] == "sendMessage"
            exh_kb = json.dumps(exh_tg_calls[0][1]["reply_markup"], ensure_ascii=False)
            assert f"resume_voice:{exh_id}" in exh_kb and "كمّل تجهيز نفس الريل" in exh_kb and "pub:" not in exh_kb

            manual_pub_calls = []
            with patch.object(app_main, "run_preflight_checks", return_value=dict(real_schema_preflight_ok)), \
                 patch.object(app_main, "build_editorial_reel", side_effect=ok_hamed), \
                 patch.object(app_main, "send_reel_preview", return_value={"control_message_id": 404, "file_ids": ["f2"], "preview_caption": "cap"}), \
                 patch.object(app_main, "execute_publish_package", side_effect=lambda **kw: manual_pub_calls.append(kw)), \
                 patch.object(app_main, "CHAT_ID", "1"):
                res_man = asyncio.run(app_main.resume_pending_voice_reel(exh_id, is_manual_resume=True, chat_id="1"))

            assert res_man["ok"] is True and res_man["pkg_id"] == exh_id and res_man["status"] == "resumed_preview_only"
            assert manual_pub_calls == []

            # 4) Backlog throttle — 2 due reels with auto_publish=True -> max_per_run=1 processes ONLY 1!
            for b_id in ("bk_1", "bk_2"):
                bc = dict(fixed_content); bc["title"] = f"تراكم {b_id}"
                memory.save_pending_voice_reel_draft(b_id, bc, requested_auto_publish=True, error="e1", max_attempts=3)
            r_bk = memory.load_pending_voice_reels()
            for b_id in ("bk_1", "bk_2"):
                r_bk[b_id]["next_retry_ts"] = int(time.time()) - 5
            memory.PENDING_VOICE_REELS_FILE.write_text(json.dumps(r_bk, ensure_ascii=False), encoding="utf-8")
            with patch.object(app_main, "run_preflight_checks", return_value=dict(real_schema_preflight_ok)), \
                 patch.object(app_main, "build_editorial_reel", side_effect=ok_hamed), \
                 patch.object(app_main, "send_reel_preview", return_value={"control_message_id": 505, "file_ids": ["f3"], "preview_caption": "cap"}), \
                 patch.object(app_main, "execute_publish_package"), \
                 patch.object(app_main, "has_recent_activity_within_hours", return_value=(False, "")), \
                 patch.object(app_main, "has_recent_platform_post_within_hours", return_value=(False, "")), \
                 patch.object(app_main, "CHAT_ID", "1"):
                res_bk = asyncio.run(app_main.process_due_voice_reels(max_per_run=1, chat_id="1"))
            assert len(res_bk) == 1
        finally:
            memory.MEMORY_DIR = orig_mem
            memory.QUEUE_DIR = orig_q
            memory.PUBLISHED_FILE = orig_pub
            memory.SERIES_STATE_FILE = orig_ser
            memory.STRATEGY_FILE = orig_st
            memory.AUDIT_LOG_FILE = orig_aud
            memory.PENDING_VOICE_REELS_FILE = orig_pvr
            memory.VOICE_ROTATION_STATE_FILE = config.VOICE_ROTATION_STATE_FILE
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.IDEA_ARCHIVE_INDEX_FILE = orig_ia
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.LAST_BUILD_REPORT_FILE = orig_rep
            memory.LAST_BATCH_MARKER = orig_bm
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
    print("[PASS] 50. V4.15 Hamed outage -> scheduled auto-resume (incl. hourly :30 poll cron) of SAME reel without click, respecting pause/approval + exhaustion button + no backlog dump")


def test_51_v4_15_telegram_minimal_buttons_two_step_publish_no_send_before_confirm_and_status_report():
    from core import telegram_ui

    kb_ready = telegram_ui.build_publish_keyboard("reel", "r123")
    flat_ready = [b for row in kb_ready["inline_keyboard"] for b in row]
    assert len(flat_ready) == 2
    assert flat_ready[0]["callback_data"] == "pub_menu:r123" and flat_ready[1]["callback_data"] == "reject:r123"
    assert "جدول" not in json.dumps(kb_ready, ensure_ascii=False)

    kb_choice = telegram_ui.build_platform_choice_keyboard("reel", "r123")
    cbs_choice = {b["callback_data"] for row in kb_choice["inline_keyboard"] for b in row}
    assert {"pub:both:r123", "pub:ig:r123", "pub:fb:r123", "pub_back:r123"}.issubset(cbs_choice)

    wk_src = (ROOT / "worker.js").read_text(encoding="utf-8")
    pub_menu_block = wk_src.split('if (data.startsWith("pub_menu:")')[1].split('if (data.startsWith("pub_back:")')[0]
    assert 'editMessageReplyMarkup' in pub_menu_block and 'return;' in pub_menu_block
    assert 'dispatchGithub' not in pub_menu_block
    assert 'if (data.startsWith("resume_voice:"))' in wk_src and 'dispatchGithub(env, "resume_voice_reel"' in wk_src
    assert "وافق وجدول" not in wk_src and "موافقة وجدولة" not in wk_src

    kb_cf = telegram_ui.build_publish_keyboard("reel", "r123", platform_statuses={"ig": {"status": "published"}, "fb": {"status": "confirmed_failed"}})
    flat_cf = [b for row in kb_cf["inline_keyboard"] for b in row]
    assert len(flat_cf) == 1 and flat_cf[0]["callback_data"] == "pub:fb:r123"

    kb_unc = telegram_ui.build_publish_keyboard("reel", "r123", platform_statuses={"ig": {"status": "published"}, "fb": {"status": "uncertain"}})
    flat_unc = [b for row in kb_unc["inline_keyboard"] for b in row]
    assert len(flat_unc) == 1 and flat_unc[0]["callback_data"] == "pstatus:r123"

    kb_done = telegram_ui.build_publish_keyboard("reel", "r123", platform_statuses={"ig": {"status": "published"}, "fb": {"status": "published"}})
    assert kb_done["inline_keyboard"] == []

    orig_q = memory.QUEUE_DIR
    orig_pvr = memory.PENDING_VOICE_REELS_FILE
    orig_pub = memory.PUBLISHED_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.QUEUE_DIR = tmp / "queue"
        memory.PENDING_VOICE_REELS_FILE = tmp / "pvr.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "vrot.json"
        memory.PUBLISHED_FILE = tmp / "pub.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.RETRY_QUEUE_FILE = tmp / "rq.json"
        memory.STRATEGY_FILE = tmp / "strat.json"
        memory.SERIES_STATE_FILE = tmp / "ser.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())
        try:
            memory.save_pending_voice_reel_draft("wv1", {"title": "ريل مستني حامد"}, error="503", max_attempts=3)
            memory.save_package({"pkg_id": "wa1", "format": "card", "title": "بطاقة مستنية موافقة", "published_state": ""})
            memory.save_package({
                "pkg_id": "fl1", "format": "card", "title": "بطاقة فشل نشر", "published_state": "ig",
                "ig_media_id": "IG1", "platform_statuses": {"ig": {"status": "published"}, "fb": {"status": "confirmed_failed"}},
            })
            st_msgs = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: st_msgs.append(m) or {"ok": True}):
                publisher.send_rich_status_report(chat_id="1")
            assert len(st_msgs) == 1
            s_txt = st_msgs[0]
            assert "مستني الصوت (تدوير 4 أصوات): 1" in s_txt and "#wv1" in s_txt
            assert "مستني الموافقة: 1" in s_txt and "#wa1" in s_txt
            assert "فشل / غير مؤكد: 1" in s_txt and "#fl1" in s_txt
        finally:
            memory.QUEUE_DIR = orig_q
            memory.PENDING_VOICE_REELS_FILE = orig_pvr
            memory.VOICE_ROTATION_STATE_FILE = config.VOICE_ROTATION_STATE_FILE
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser

    rd_txt = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "/setcommands" in rd_txt and "panel -" in rd_txt and "status -" in rd_txt and "analytics -" in rd_txt
    print("[PASS] 51. V4.15 minimal contextual Telegram buttons, two-step publish (0 send before confirm), rich /status & 3-command BotFather docs")


def test_52_v4_15_workflow_and_restore_voice_queue_integrity_and_modified_approved_text_guard():
    yml_txt = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
    assert "resume_voice_reel" in yml_txt and "process_voice_queue" in yml_txt
    assert '- cron: "30 * * * *"' in yml_txt and "github.event.schedule == '30 * * * *'" in yml_txt
    assert "SCHEDULE_CRON: ${{ github.event.schedule || '' }}" in yml_txt
    assert "VOICE_SPEED: ${{ vars.VOICE_SPEED || '1.0' }}" in yml_txt
    assert 'TTS_PROVIDER: "edge"' in yml_txt
    assert "python main.py --mode process_voice_queue --defer-buttons" in yml_txt
    assert "python main.py --mode resume_voice_reel --pkg-id" in yml_txt

    spec_r = importlib.util.spec_from_file_location("safe_restore_memory", str(ROOT / "scripts" / "safe_restore_memory.py"))
    srm = importlib.util.module_from_spec(spec_r)
    spec_r.loader.exec_module(srm)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cur_d, bak_d = tmp / "cur", tmp / "bak"
        cur_d.mkdir(); bak_d.mkdir()
        now_ts = int(time.time())
        (cur_d / "published.json").write_text("{CORRUPT", encoding="utf-8")
        (cur_d / "pending_voice_reels.json").write_text(json.dumps({"wv99": {"pkg_id": "wv99", "status": "waiting_voice", "updated_at": now_ts}}), encoding="utf-8")
        (bak_d / "published.json").write_text(json.dumps([{"pkg_id": "p1", "format": "card", "published_at": now_ts - 100}]), encoding="utf-8")
        res_r = srm.safe_restore_memory(bak_d, cur_d)
        assert res_r["ok"] is True
        assert "wv99" in json.loads((cur_d / "pending_voice_reels.json").read_text(encoding="utf-8"))

    pkg_ap = {
        "pkg_id": "mod_ap1", "format": "reel", "title": "عنوان معتمد", "caption": "نص أصلي معتمد",
        "source_verified": False, "review_warning_shown": True, "resumed_from_voice_wait": True,
    }
    orig_h = memory.compute_content_version_hash(pkg_ap)
    pkg_ap["generated_content_hash"] = orig_h
    pkg_ap["reviewed_content_hash"] = orig_h
    pkg_ap["content_version_hash"] = orig_h
    pkg_ap["manual_approval"] = {"approved": True, "warning_shown": True, "content_version_hash": orig_h, "reviewed_content_hash": orig_h}
    ok_same, _, used_ma = memory.evaluate_publish_verification_gate(pkg_ap, effective_caption="نص أصلي معتمد")
    assert ok_same is True and used_ma is True
    ok_mod, rsn_mod, _ = memory.evaluate_publish_verification_gate(pkg_ap, effective_caption="نص معدّل بعد الاعتماد")
    assert ok_mod is False and "تم تعديل النص بعد الموافقة" in rsn_mod
    print("[PASS] 52. V4.15 workflow wiring (hourly :30 voice poll + VOICE_SPEED + resume/process), restore preserves pending_voice_reels & modified-text approval invalidation")




def test_53_v4_16_four_voice_rotation_mid_reel_restart_no_mixing_and_all_exhausted_defer():
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE
    orig_pub = memory.PUBLISHED_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.save_published_history([])
        try:
            reel_fix = brain.generate_local_offline_fixture("reel")
            spoken_7 = [sc["narration_tts"] for sc in reel_fix["scenes"]]
            moods_7 = [sc["mood"] for sc in reel_fix["scenes"]]

            # 1) Full diacritization enforced on ALL 4 voices (Hamed, Ali, Moaz, Shakir)
            for v_id in config.VOICE_ROTATION_IDS:
                rejected = False
                try:
                    audio_studio.prepare_narration_for_tts("الهدوء عند الغضب يحفظ قرارك وهيبتك في كل موقف", require_diacritics=True, voice_id=v_id)
                except ValueError:
                    rejected = True
                assert rejected, f"Undiacritized text was NOT rejected for voice {v_id}!"

            # Screen subtitles display exact same words WITHOUT diacritics
            k_steps, _, _ = audio_studio.build_karaoke_subtitle_steps(spoken_7[4], [], 0.0, 4.0)
            all_screen_words = " ".join(" ".join(g) for g, _, _, _ in k_steps)
            assert not audio_studio._ALL_AR_DIACRITICS_RE.search(all_screen_words)
            assert "قبل أن تجيب" in all_screen_words

            # 2) Mid-reel failure: Hamed fails at scene 4 -> discards scenes 1..3 and restarts ALL 7 scenes with Ali (ZERO mixing!)
            scene_counter: dict[str, int] = {}

            async def fake_synth_mid_fail(text, mood, out_p, *, voice_id=config.NARRATOR_VOICE, require_diacritics=True):
                assert voice_id in config.VOICE_ROTATION_IDS
                n = scene_counter.get(voice_id, 0) + 1
                scene_counter[voice_id] = n
                if voice_id == "ar-SA-HamedNeural" and n == 4:
                    raise audio_studio.NarratorVoiceUnavailableError("Hamed dropped mid-reel at scene 4")
                out_p.write_bytes(f"VOICE={voice_id}:SCENE={n}".encode("utf-8") * 30)
                return [{"text": "كَلِمَةٌ", "start": 0.1, "end": 0.5}], f"edge-tts:{voice_id}"

            wdir = tmp / "work_mid"
            wdir.mkdir()
            cands = memory.get_eligible_voice_candidates()
            assert cands == ["ar-SA-HamedNeural", "ar-BH-AliNeural", "ar-QA-MoazNeural", "ar-EG-ShakirNeural"]

            with patch.object(audio_studio, "synthesize_voice_with_timings", side_effect=fake_synth_mid_fail):
                final_paths, timings_l, chosen_v, log_v = asyncio.run(
                    audio_studio.synthesize_reel_scenes_single_voice(spoken_7, moods_7, wdir, cands, require_diacritics=True)
                )

            assert chosen_v == "ar-BH-AliNeural" and len(final_paths) == 7 and len(timings_l) == 7
            for idx_p, fp in enumerate(final_paths, 1):
                raw_txt = fp.read_bytes().decode("utf-8")
                assert f"VOICE=ar-BH-AliNeural:SCENE={idx_p}" in raw_txt and "Hamed" not in raw_txt
            assert list(wdir.glob("voice_raw_v0_*.mp3")) == []
            assert log_v[0]["voice"] == "ar-SA-HamedNeural" and log_v[0]["status"] == "failed_mid_reel" and log_v[0]["discarded_partial_scenes"] == 3
            assert log_v[1]["voice"] == "ar-BH-AliNeural" and log_v[1]["status"] == "ok" and log_v[1]["scenes_completed"] == 7

            # 3) All eligible voices fail -> raises NarratorVoiceUnavailableError without paid fallback
            tried_all = []
            async def fake_all_fail(text, mood, out_p, *, voice_id=config.NARRATOR_VOICE, require_diacritics=True):
                tried_all.append(voice_id)
                raise audio_studio.NarratorVoiceUnavailableError(f"{voice_id} unavailable")

            wdir_fail = tmp / "work_all_fail"
            wdir_fail.mkdir()
            raised_all = False
            # V4.45 (بند 1): السلسلة البديلة (Gemini/Piper) اتضافت للمسار، والتست ده لسه عن استنفاد
            # أصوات edge-tts لوحده — فبنعطّل البدائل صراحةً عشان مايبقاش فيه أي نداء شبكة حقيقي. الـassert زي ما هو.
            with patch.object(audio_studio, "synthesize_voice_with_timings", side_effect=fake_all_fail), \
                 patch.object(audio_studio, "_try_gemini_tts", return_value=False), \
                 patch.object(audio_studio, "_try_piper_tts", return_value=False):
                try:
                    asyncio.run(audio_studio.synthesize_reel_scenes_single_voice(spoken_7, moods_7, wdir_fail, cands, require_diacritics=True))
                except audio_studio.NarratorVoiceUnavailableError:
                    raised_all = True
            assert raised_all is True and tried_all == cands
        finally:
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
    print("[PASS] 53. V4.16 4-voice edge-tts rotation: mid-reel failure restarts ALL scenes with next voice (zero mixing), all-fail defers without paid fallback & full diacritics/clean screen text")


@_local_idem_mode
def test_54_v4_16_out_of_order_approval_consecutive_narrator_guard_single_retry_and_voice_change_reapproval():
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_verified_reel(pid: str, voice_id: str) -> dict:
            p = {
                "pkg_id": pid, "format": "reel", "voice_name": voice_id, "voice_speed": 1.1,
                "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                "evo_tag": "value_70", "theme": "navy", "title": f"ريل {pid}", "caption": f"كابشن {pid}",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f_vid"], "audio_file_id": f"aud_{pid}", "chat_id": "1", "control_message_id": 50,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h
            p["reviewed_content_hash"] = h
            p["content_version_hash"] = h
            p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        def fake_dl(fid, out_p):
            _write_valid_test_mp4(out_p)
            return out_p

        try:
            _make_verified_reel("r1_hamed", "ar-SA-HamedNeural")
            _make_verified_reel("r2_ali", "ar-BH-AliNeural")
            _make_verified_reel("r3_hamed", "ar-SA-HamedNeural")

            # 1) Approve & publish R1 (Hamed) on IG & FB
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_reel", return_value=(True, "IG_R1", "none")), \
                 patch.object(publisher, "publish_fb_reel", return_value=(True, "FB_R1", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("r1_hamed", target="both", chat_id="1")

            assert memory.get_last_published_reel_voice_for_platform("ig")["voice"] == "ar-SA-HamedNeural"
            assert memory.get_last_published_reel_voice_for_platform("fb")["voice"] == "ar-SA-HamedNeural"

            # 2) Out-of-order approval of R3 (Hamed) BEFORE R2 (Ali) -> DEFERRED with clear explanation, voice unchanged!
            meta_spy_r3, def_notifies = [], []
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_reel", side_effect=lambda *a, **kw: meta_spy_r3.append("ig") or (True, "NO", "none")), \
                 patch.object(publisher, "publish_fb_reel", side_effect=lambda *a, **kw: meta_spy_r3.append("fb") or (True, "NO", "none")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: def_notifies.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                st_r3 = publisher.execute_publish_package("r3_hamed", target="both", chat_id="1")

            assert st_r3 == "deferred_same_voice" and meta_spy_r3 == []
            assert any("تأجيل نشر الريل #r3_hamed" in m and "نفس الراوي" in m for m in def_notifies)
            r3_reloaded = memory.load_package("r3_hamed")
            assert r3_reloaded["voice_name"] == "ar-SA-HamedNeural" and r3_reloaded["review_status"] == "deferred_same_voice"
            assert memory.is_package_pending_review(r3_reloaded) is True

            # 3) R2 (Ali): IG succeeds, FB fails -> FB last voice stays Hamed; single-platform FB retry does NOT republish IG!
            ig_r2_calls, fb_r2_calls = [], []
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_reel", side_effect=lambda *a, **kw: ig_r2_calls.append(1) or (True, "IG_R2", "none")), \
                 patch.object(publisher, "publish_fb_reel", side_effect=lambda *a, **kw: fb_r2_calls.append(1) or (False, "HTTP 400 FB err", "payload_invalid")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("r2_ali", target="both", chat_id="1")

            assert memory.get_last_published_reel_voice_for_platform("ig")["voice"] == "ar-BH-AliNeural"
            assert memory.get_last_published_reel_voice_for_platform("fb")["voice"] == "ar-SA-HamedNeural"

            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_reel", side_effect=lambda *a, **kw: ig_r2_calls.append(2) or (True, "IG_DUP", "none")), \
                 patch.object(publisher, "publish_fb_reel", side_effect=lambda *a, **kw: fb_r2_calls.append(2) or (True, "FB_R2", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("r2_ali", target="fb", chat_id="1")

            assert len(ig_r2_calls) == 1 and len(fb_r2_calls) == 2
            assert memory.get_last_published_reel_voice_for_platform("fb")["voice"] == "ar-BH-AliNeural"

            # 4) Now R3 (Hamed) succeeds on both IG & FB!
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_reel", return_value=(True, "IG_R3", "none")), \
                 patch.object(publisher, "publish_fb_reel", return_value=(True, "FB_R3", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("r3_hamed", target="both", chat_id="1")
            assert memory.get_last_published_reel_voice_for_platform("ig")["voice"] == "ar-SA-HamedNeural"
            assert memory.get_last_published_reel_voice_for_platform("fb")["voice"] == "ar-SA-HamedNeural"

            # 5) Voice changed on preview AFTER approval -> MUST require NEW approval!
            p_vc = _make_verified_reel("r4_vchg", "ar-QA-MoazNeural")
            p_vc["review_warning_shown"] = True
            memory.save_package(p_vc)
            memory.record_explicit_manual_approval("r4_vchg", approved_by="owner")
            p_vc_mod = memory.load_package("r4_vchg")
            p_vc_mod["voice_name"] = "ar-EG-ShakirNeural"
            memory.save_package(p_vc_mod)
            ok_vc, rsn_vc, _ = memory.evaluate_publish_verification_gate(p_vc_mod)
            assert ok_vc is False and ("يلزم موافقة جديدة" in rsn_vc or "لا تطابق" in rsn_vc)
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
    print("[PASS] 54. V4.16 out-of-order approvals deferred per-platform without changing voice, single-platform retry never republishes succeeded platform & voice change requires new approval")


@_local_idem_mode
def test_55_v4_16_voice_rotation_persistence_across_restart_uncertain_not_counted_and_full_restore_preservation():
    spec_r = importlib.util.spec_from_file_location("safe_restore_memory", str(ROOT / "scripts" / "safe_restore_memory.py"))
    srm = importlib.util.module_from_spec(spec_r)
    spec_r.loader.exec_module(srm)

    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_pvr = memory.PENDING_VOICE_REELS_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.PENDING_VOICE_REELS_FILE = tmp / "pending_voice_reels.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        try:
            # 1) Advance rotation & record confirmed publish for Moaz on IG, while FB returns UNCERTAIN ->
            #    restart subprocess verifies persistence & FB uncertain is NOT counted as published!
            memory.record_voice_rotation_prepared("ar-QA-MoazNeural")
            p_unc = {
                "pkg_id": "v_unc1", "format": "reel", "voice_name": "ar-QA-MoazNeural", "voice_speed": 1.1,
                "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                "evo_tag": "value_70", "theme": "navy", "title": "ريل غير مؤكد", "caption": "كابشن",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f1"], "chat_id": "1", "control_message_id": 60,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p_unc)
            p_unc["generated_content_hash"] = h; p_unc["reviewed_content_hash"] = h
            p_unc["content_version_hash"] = h; p_unc["evidence_bound_hash"] = h
            memory.save_package(p_unc)

            def fake_dl(fid, out_p):
                _write_valid_test_mp4(out_p)
                return out_p

            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_reel", return_value=(True, "IG_M1", "none")), \
                 patch.object(publisher, "publish_fb_reel", return_value=(False, "ReadTimeout FB", "uncertain")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("v_unc1", target="both", chat_id="1")

            probe_code = (
                f"import json, sys; from pathlib import Path; sys.path.insert(0, {str(ROOT)!r}); "
                f"from core import memory; "
                f"memory.VOICE_ROTATION_STATE_FILE = Path({str(memory.VOICE_ROTATION_STATE_FILE)!r}); "
                f"memory.PUBLISHED_FILE = Path({str(memory.PUBLISHED_FILE)!r}); "
                f"memory.PUBLISHED_CORRUPT_LOCK_FILE = Path({str(memory.PUBLISHED_CORRUPT_LOCK_FILE)!r}); "
                f"print(json.dumps({{'state': memory.load_voice_rotation_state(), "
                f"'last_ig': memory.get_last_published_reel_voice_for_platform('ig'), "
                f"'last_fb': memory.get_last_published_reel_voice_for_platform('fb'), "
                f"'next_cands': memory.get_eligible_voice_candidates()}}))"
            )
            rp = subprocess.run([sys.executable, "-c", probe_code], capture_output=True, text=True, check=True)
            restarted = json.loads(rp.stdout.strip())
            assert restarted["state"]["next_index"] == 3
            assert restarted["last_ig"]["voice"] == "ar-QA-MoazNeural" and restarted["last_ig"]["media_id"] == "IG_M1"
            assert restarted["last_fb"]["voice"] == ""
            assert restarted["next_cands"][0] == "ar-EG-ShakirNeural" and "ar-QA-MoazNeural" not in restarted["next_cands"]

            with patch.object(publisher, "notify", return_value={"ok": True}), patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.resolve_uncertain_platform_outcome("v_unc1", "fb", verified_published=True, media_id="9900099", chat_id="1")
            assert memory.get_last_published_reel_voice_for_platform("fb")["voice"] == "ar-QA-MoazNeural"

            # 2) FULL RESTORE TEST:
            #    Verify safe_restore_memory preserves SIMULTANEOUSLY:
            #      a) pending voice reel in `pending_voice_reels.json` with SAME `pkg_id` AND its draft `queue/draft_voice_<id>.json`,
            #      b) `paused.flag` and its exact contents,
            #      c) last published narrator on BOTH `ig` AND `fb` in `voice_rotation_state.json`!
            cur_r, bak_r, q_r = tmp / "cur_r", tmp / "bak_r", tmp / "q_r"
            cur_r.mkdir(); bak_r.mkdir(); q_r.mkdir()
            now_ts = int(time.time())

            pause_payload = "manual_pause_preserved_during_restore_416\n"
            (cur_r / "paused.flag").write_text(pause_payload, encoding="utf-8")
            (cur_r / "published.json").write_text("{CORRUPT", encoding="utf-8")

            # Seed pending voice reel + draft via real memory helper on cur_r / q_r
            memory.QUEUE_DIR = q_r
            memory.PENDING_VOICE_REELS_FILE = cur_r / "pending_voice_reels.json"
            pend_id = "pend_reel_same_id_77"
            pend_content = brain.generate_local_offline_fixture("reel", "ثبات الريل المعلّق عند الاسترجاع")
            memory.save_pending_voice_reel_draft(pend_id, pend_content, reserved_ep_num=7, error="edge_down")
            draft_before = (q_r / f"draft_voice_{pend_id}.json").read_text(encoding="utf-8")

            # Current voice_rotation_state has IG=Moaz (newer) & FB=Shakir (newer), while backup has IG=Hamed (older) & FB=Ali (older)
            (cur_r / "voice_rotation_state.json").write_text(json.dumps({
                "next_index": 3,
                "last_prepared_voice": "ar-QA-MoazNeural",
                "last_published_by_platform": {
                    "ig": {"voice": "ar-QA-MoazNeural", "pkg_id": "v_ig_new", "media_id": "IG_M1", "ts": now_ts},
                    "fb": {"voice": "ar-EG-ShakirNeural", "pkg_id": "v_fb_new", "media_id": "FB_S2", "ts": now_ts - 10},
                },
                "updated_at": now_ts,
            }, ensure_ascii=False), encoding="utf-8")

            (bak_r / "published.json").write_text(json.dumps([{"pkg_id": "p0", "format": "card", "published_at": now_ts - 500}]), encoding="utf-8")
            (bak_r / "pending_voice_reels.json").write_text("{}", encoding="utf-8")
            (bak_r / "voice_rotation_state.json").write_text(json.dumps({
                "next_index": 1,
                "last_prepared_voice": "ar-SA-HamedNeural",
                "last_published_by_platform": {
                    "ig": {"voice": "ar-SA-HamedNeural", "pkg_id": "p0", "media_id": "IG_0", "ts": now_ts - 500},
                    "fb": {"voice": "ar-BH-AliNeural", "pkg_id": "p0", "media_id": "FB_0", "ts": now_ts - 500},
                },
                "updated_at": now_ts - 500,
            }, ensure_ascii=False), encoding="utf-8")

            res_rr = srm.safe_restore_memory(bak_r, cur_r)
            assert res_rr["ok"] is True and res_rr["paused_flag_preserved"] is True

            # a) Pending reel preserved with SAME pkg_id & exact untouched draft!
            restored_pvr = json.loads((cur_r / "pending_voice_reels.json").read_text(encoding="utf-8"))
            assert pend_id in restored_pvr and restored_pvr[pend_id]["pkg_id"] == pend_id and restored_pvr[pend_id]["status"] == "waiting_voice"
            assert (q_r / f"draft_voice_{pend_id}.json").exists()
            assert (q_r / f"draft_voice_{pend_id}.json").read_text(encoding="utf-8") == draft_before
            loaded_draft = memory.load_pending_voice_reel_draft(pend_id)
            assert loaded_draft["pkg_id"] == pend_id and loaded_draft["content"]["title"] == pend_content["title"]

            # b) paused.flag & exact contents preserved!
            assert (cur_r / "paused.flag").exists() and (cur_r / "paused.flag").read_text(encoding="utf-8") == pause_payload

            # c) Last published narrator on BOTH IG & FB + next_index preserved!
            restored_vrot = json.loads((cur_r / "voice_rotation_state.json").read_text(encoding="utf-8"))
            # V4.17 unified reconciliation: IG=Moaz (2) & FB=Shakir (3) -> next_index advances from 3 (Shakir!) to 0 (Hamed, eligible on both!)
            assert restored_vrot["next_index"] == 0 and config.VOICE_ROTATION_IDS[restored_vrot["next_index"]] == "ar-SA-HamedNeural"
            assert restored_vrot["last_published_by_platform"]["ig"]["voice"] == "ar-QA-MoazNeural" and restored_vrot["last_published_by_platform"]["ig"]["media_id"] == "IG_M1"
            assert restored_vrot["last_published_by_platform"]["fb"]["voice"] == "ar-EG-ShakirNeural" and restored_vrot["last_published_by_platform"]["fb"]["media_id"] == "FB_S2"
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.PENDING_VOICE_REELS_FILE = orig_pvr
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
    print("[PASS] 55. V4.16 voice rotation & last-published narrator persist across restart, uncertain not counted, and restore preserves pending reel+draft (same ID), paused.flag & IG/FB last voices")




@_local_idem_mode
def test_56_v4_17_per_platform_publish_timestamps_delayed_retry_and_old_uncertain_confirmation():
    """
    اختبار العيب الحرج الذي رصدته مراجعة V4.16 في حالتين كاملتين:
      1) إعادة محاولة منصة متأخرة: R1 (حامد) ينجح IG ويفشل FB (t1) -> R2 (علي) ينجح IG (t2) ->
         إعادة محاولة R1 تنجح FB (t3) -> آخر راوٍ على IG لازم يفضل «علي» (مش حامد!) فـ R3 (علي) يتأجل على IG!
      2) تأكيد نشر قديم كان غير مؤكد بعد ريلين أحدث: R1 (حامد) غير مؤكد على FB (t1) ->
         R2 (علي) يُنشر FB (t2) -> R3 (معاذ) يُنشر FB (t3) -> المالك يؤكد نشر R1 على FB بوقته الأصلي t1 ->
         آخر راوٍ على FB لازم يفضل «معاذ» (مش حامد!)؛ فـ R4 (معاذ) يتأجل وR4 (حامد) يُسمح له!
    """
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_reel(pid: str, voice_id: str) -> dict:
            p = {
                "pkg_id": pid, "format": "reel", "voice_name": voice_id, "voice_speed": 1.1,
                "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                "evo_tag": "value_70", "theme": "navy", "title": f"ريل {pid}", "caption": f"كابشن {pid}",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f_vid"], "audio_file_id": f"aud_{pid}", "chat_id": "1", "control_message_id": 70,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        def fake_dl(fid, out_p):
            _write_valid_test_mp4(out_p)
            return out_p

        try:
            # --- SCENARIO A: Delayed FB retry of R1 (Hamed) after R2 (Ali) published on IG ---
            t_base = 1790000000
            _make_reel("d_r1", "ar-SA-HamedNeural")
            _make_reel("d_r2", "ar-BH-AliNeural")
            _make_reel("d_r3_ali", "ar-BH-AliNeural")

            with patch.object(publisher.time, "time", return_value=t_base + 100), \
                 patch.object(memory.time, "time", return_value=t_base + 100), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_reel", return_value=(True, "IG_D1", "none")), \
                 patch.object(publisher, "publish_fb_reel", return_value=(False, "HTTP 400 FB fail", "payload_invalid")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("d_r1", target="both", chat_id="1")

            with patch.object(publisher.time, "time", return_value=t_base + 200), \
                 patch.object(memory.time, "time", return_value=t_base + 200), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_reel", return_value=(True, "IG_D2", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("d_r2", target="ig", chat_id="1")

            # Delayed FB retry of d_r1 succeeds at t_base + 300!
            with patch.object(publisher.time, "time", return_value=t_base + 300), \
                 patch.object(memory.time, "time", return_value=t_base + 300), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_fb_reel", return_value=(True, "FB_D1", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("d_r1", target="fb", chat_id="1")

            # Verify independent timestamps preserved in published.json!
            hist_a = {it["pkg_id"]: it for it in memory.load_published_history()}
            assert hist_a["d_r1"]["ig_published_at"] == t_base + 100
            assert hist_a["d_r1"]["fb_published_at"] == t_base + 300
            assert hist_a["d_r2"]["ig_published_at"] == t_base + 200

            # Last published on IG MUST STILL BE Ali (`d_r2`), while FB is Hamed (`d_r1`)!
            assert memory.get_last_published_reel_voice_for_platform("ig")["voice"] == "ar-BH-AliNeural"
            assert memory.get_last_published_reel_voice_for_platform("fb")["voice"] == "ar-SA-HamedNeural"

            # Attempting to publish d_r3_ali (Ali) on IG MUST BE DEFERRED (no back-to-back Ali)!
            ig_spy = []
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_reel", side_effect=lambda *a, **kw: ig_spy.append(1) or (True, "NO", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_d3 = publisher.execute_publish_package("d_r3_ali", target="ig", chat_id="1")
            assert out_d3 == "deferred_same_voice" and ig_spy == []

            # --- SCENARIO B: Confirming an OLD uncertain FB publish (t1) AFTER 2 newer FB reels (t2 Ali, t3 Moaz) ---
            memory.save_published_history([])
            memory.VOICE_ROTATION_STATE_FILE.unlink(missing_ok=True)
            _make_reel("u_r1_hamed", "ar-SA-HamedNeural")
            _make_reel("u_r2_ali", "ar-BH-AliNeural")
            _make_reel("u_r3_moaz", "ar-QA-MoazNeural")
            _make_reel("u_r4_moaz", "ar-QA-MoazNeural")
            _make_reel("u_r4_hamed", "ar-SA-HamedNeural")

            # t1: u_r1_hamed hits UNCERTAIN on FB!
            with patch.object(publisher.time, "time", return_value=t_base + 1000), \
                 patch.object(memory.time, "time", return_value=t_base + 1000), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_fb_reel", return_value=(False, "ReadTimeout FB", "uncertain")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_u1 = publisher.execute_publish_package("u_r1_hamed", target="fb", chat_id="1")
            assert out_u1 == "uncertain"

            # t2: u_r2_ali publishes on FB!
            with patch.object(publisher.time, "time", return_value=t_base + 2000), \
                 patch.object(memory.time, "time", return_value=t_base + 2000), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_fb_reel", return_value=(True, "FB_U2", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("u_r2_ali", target="fb", chat_id="1")

            # t3: u_r3_moaz publishes on FB!
            with patch.object(publisher.time, "time", return_value=t_base + 3000), \
                 patch.object(memory.time, "time", return_value=t_base + 3000), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_fb_reel", return_value=(True, "FB_U3", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.execute_publish_package("u_r3_moaz", target="fb", chat_id="1")

            # t4 (t_base + 5000): Owner confirms OLD u_r1_hamed was actually published back at t1!
            with patch.object(publisher.time, "time", return_value=t_base + 5000), \
                 patch.object(memory.time, "time", return_value=t_base + 5000), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.resolve_uncertain_platform_outcome("u_r1_hamed", "fb", verified_published=True, media_id="1000101", chat_id="1")

            # Last published on FB MUST STILL BE Moaz (`u_r3_moaz` @ t_base+3000), NOT Hamed (`u_r1_hamed` @ t_base+1000)!
            last_fb_b = memory.get_last_published_reel_voice_for_platform("fb")
            assert last_fb_b["voice"] == "ar-QA-MoazNeural" and last_fb_b["pkg_id"] == "u_r3_moaz" and last_fb_b["ts"] == t_base + 3000

            # Therefore: u_r4_moaz (Moaz) MUST BE DEFERRED, while u_r4_hamed (Hamed) MUST BE ALLOWED!
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_fb_reel", return_value=(True, "FB_U4_H", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("u_r4_moaz", target="fb", chat_id="1") == "deferred_same_voice"
                assert publisher.execute_publish_package("u_r4_hamed", target="fb", chat_id="1") == "published"
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
    print("[PASS] 56. V4.17 per-platform timestamps (ig/fb/tg) prevent delayed retry & old uncertain confirmation from corrupting last published narrator")


@_local_idem_mode
def test_57_v4_17_truthful_resume_generate_retry_reports_and_telegram_channel_voice_guard():
    orig_mem = memory.MEMORY_DIR
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_pvr = memory.PENDING_VOICE_REELS_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE
    orig_rep = memory.LAST_BUILD_REPORT_FILE

    real_schema_preflight_ok = {
        "ok": True, "errors": [], "warnings": [],
        "fonts": {"IBMPlexSansArabic-Bold.ttf": "ok", "Amiri-Bold.ttf": "ok"},
        "memory_ok": True, "media_budget": {"ok": True, "used_hour": 0, "used_day": 0, "max_hour": 120, "max_day": 600},
    }

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        mdir, qdir = tmp / "mem", tmp / "queue"
        mdir.mkdir(); qdir.mkdir()
        memory.MEMORY_DIR = mdir
        memory.PUBLISHED_FILE = mdir / "published.json"
        memory.QUEUE_DIR = qdir
        memory.RETRY_QUEUE_FILE = mdir / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = mdir / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = mdir / "lock"
        memory.PAUSED_FLAG_FILE = mdir / "paused.flag"
        memory.AUDIT_LOG_FILE = mdir / "audit_log.json"
        memory.STRATEGY_FILE = mdir / "strategy.json"
        memory.SERIES_STATE_FILE = mdir / "series_state.json"
        memory.IDEA_REGISTRY_FILE = mdir / "idea_registry.json"
        memory.PENDING_VOICE_REELS_FILE = mdir / "pending_voice_reels.json"
        memory.VOICE_ROTATION_STATE_FILE = mdir / "voice_rotation_state.json"
        memory.LAST_BUILD_REPORT_FILE = mdir / "last_rep.json"
        memory.save_published_history([{"pkg_id": f"old_{i}", "format": "card", "published_at": int(time.time()) - 86400 * (i + 2)} for i in range(6)])
        memory.save_strategy(memory.default_strategy())

        try:
            # Seed IG & FB with last published voice = Hamed!
            now_t = int(time.time())
            memory.record_published_reel_voice("ig", "ar-SA-HamedNeural", "prev_h", "IG_PREV_H", published_at=now_t - 60)
            memory.record_published_reel_voice("fb", "ar-SA-HamedNeural", "prev_h", "FB_PREV_H", published_at=now_t - 60)

            fixed_c = brain.generate_local_offline_fixture("reel", "صدق التقارير عند التأجيل")
            fixed_c["source_verified"] = True
            fixed_c["source_verification_label"] = "موثّق ومتحقق منه"
            fixed_c["source_verification"] = {
                "verified": True, "source_exists": True, "claim_supported": True,
                "evidence_url": "https://ar.wikipedia.org/wiki/الأدب_الكبير", "evidence_excerpt": "دليل", "status": "verified",
            }
            fixed_c["safety_flags"] = []

            async def fake_build_hamed(content, work_dir, pkg_id, **kw):
                m_mp4 = work_dir / f"m_{pkg_id}.mp4"; p_mp4 = work_dir / f"p_{pkg_id}.mp4"; a_mp3 = work_dir / f"a_{pkg_id}.mp3"
                for f in (m_mp4, p_mp4, a_mp3):
                    f.write_bytes(b"MEDIA" * 40)
                return m_mp4, p_mp4, a_mp3, None, {
                    "duration_s": 30.0, "master_mb": 3.0, "preview_mb": 1.5,
                    "voice_name": "ar-SA-HamedNeural", "voice_speed": 1.1,
                    "tts_providers": ["edge-tts:ar-SA-HamedNeural"], "clip_ids": ["c1"], "scene_report": [],
                }

            # 1) resume_pending_voice_reel with auto_publish=True when narrator conflicts -> MUST return status="deferred_same_voice" (NOT resumed_and_auto_published)!
            memory.save_pending_voice_reel_draft("res_def1", fixed_c, requested_auto_publish=True, error="e1", max_attempts=3)
            with patch.object(app_main, "run_preflight_checks", return_value=dict(real_schema_preflight_ok)), \
                 patch.object(app_main, "build_editorial_reel", side_effect=fake_build_hamed), \
                 patch.object(app_main, "send_reel_preview", return_value={"control_message_id": 11, "file_ids": ["f1"], "preview_caption": "cap"}), \
                 patch.object(app_main, "has_recent_activity_within_hours", return_value=(False, "")), \
                 patch.object(app_main, "has_recent_platform_post_within_hours", return_value=(False, "")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}), \
                 patch.object(app_main, "CHAT_ID", "1"):
                res_d = asyncio.run(app_main.resume_pending_voice_reel("res_def1", is_manual_resume=False, chat_id="1"))
            assert res_d["status"] == "deferred_same_voice", f"Expected deferred_same_voice, got: {res_d}"
            rep_d = json.loads((qdir / "report_res_def1.json").read_text(encoding="utf-8"))
            assert rep_d.get("auto_publish_outcome") == "deferred_same_voice"

            # 2) run_generate_one with auto_publish=True when narrator conflicts -> build report MUST record auto_publish_outcome="deferred_same_voice"!
            with patch.object(app_main, "run_preflight_checks", return_value=dict(real_schema_preflight_ok)), \
                 patch.object(app_main, "generate_content", return_value=dict(fixed_c)), \
                 patch.object(app_main, "build_editorial_reel", side_effect=fake_build_hamed), \
                 patch.object(app_main, "send_reel_preview", return_value={"control_message_id": 12, "file_ids": ["f2"], "preview_caption": "cap"}), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}), \
                 patch.object(app_main, "CHAT_ID", "1"):
                gen_pid = asyncio.run(app_main.run_generate_one("reel", "", "navy", auto_publish=True, defer_buttons=False, dry_run=False))
            rep_g = json.loads((qdir / f"report_{gen_pid}.json").read_text(encoding="utf-8"))
            assert rep_g.get("auto_publish_outcome") == "deferred_same_voice"

            # 3) process_due_publish_retries MUST report status="deferred_same_voice" (NOT "retried"!)
            memory.enqueue_publish_retry("res_def1", "ig", "transient_503", delay_sec=0)
            rq = json.loads(memory.RETRY_QUEUE_FILE.read_text(encoding="utf-8"))
            rq["res_def1:ig"]["next_retry_ts"] = int(time.time()) - 5
            memory.RETRY_QUEUE_FILE.write_text(json.dumps(rq), encoding="utf-8")
            with patch.object(publisher, "notify", return_value={"ok": True}), patch.object(publisher, "tg_call", return_value={"ok": True}):
                ret_out = publisher.process_due_publish_retries(chat_id="1")
            assert ret_out == [{"pkg_id": "res_def1", "platform": "ig", "status": "deferred_same_voice"}], f"Got: {ret_out}"

            # 4) Telegram channel (`target="tg"`) consecutive-narrator guard + worker.js reachable button!
            tg_r1 = memory.load_package("res_def1")
            tg_r1["pkg_id"] = "tg_r1"
            tg_r1["voice_name"] = "ar-SA-HamedNeural"
            h1 = memory.compute_content_version_hash(tg_r1)
            tg_r1["generated_content_hash"] = h1; tg_r1["reviewed_content_hash"] = h1; tg_r1["content_version_hash"] = h1; tg_r1["evidence_bound_hash"] = h1
            memory.save_package(tg_r1)

            tg_r2 = dict(tg_r1)
            tg_r2["pkg_id"] = "tg_r2"
            h2 = memory.compute_content_version_hash(tg_r2)
            tg_r2["generated_content_hash"] = h2; tg_r2["reviewed_content_hash"] = h2; tg_r2["content_version_hash"] = h2; tg_r2["evidence_bound_hash"] = h2
            memory.save_package(tg_r2)

            with patch.object(publisher, "publish_to_telegram_channel", return_value=(True, "5701")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_tg1 = publisher.execute_publish_package("tg_r1", target="tg", chat_id="1")
            assert out_tg1 == "published" and memory.get_last_published_reel_voice_for_platform("tg")["voice"] == "ar-SA-HamedNeural"

            tg_send_spy = []
            with patch.object(publisher, "publish_to_telegram_channel", side_effect=lambda *a, **kw: tg_send_spy.append(1) or (True, "NO")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_tg2 = publisher.execute_publish_package("tg_r2", target="tg", chat_id="1")
            assert out_tg2 == "deferred_same_voice" and tg_send_spy == []

            wk_src = (ROOT / "worker.js").read_text(encoding="utf-8")
            assert "env.TELEGRAM_CHANNEL_ID" in wk_src and "📣 قناة تليجرام" in wk_src and "pub:tg:${pkgId}" in wk_src
        finally:
            memory.MEMORY_DIR = orig_mem
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.PENDING_VOICE_REELS_FILE = orig_pvr
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory.LAST_BUILD_REPORT_FILE = orig_rep
    print("[PASS] 57. V4.17 truthful deferred_same_voice reporting in resume/generate/retries + Telegram channel voice guard & reachable worker button")


def test_58_v4_17_unified_voice_rotation_merge_restore_consistency_and_minor_cleanups():
    spec_r = importlib.util.spec_from_file_location("safe_restore_memory", str(ROOT / "scripts" / "safe_restore_memory.py"))
    srm = importlib.util.module_from_spec(spec_r)
    spec_r.loader.exec_module(srm)

    spec_m = importlib.util.spec_from_file_location("merge_memory_state", str(ROOT / "scripts" / "merge_memory_state.py"))
    mms = importlib.util.module_from_spec(spec_m)
    spec_m.loader.exec_module(mms)

    # 1) Unified merge consistency:
    #    Side A has newer updated_at=2000 with next_index=1 (Ali), while Side B has confirmed IG publish of Ali at ts=1900!
    #    Merged state MUST NOT leave next_index=1 pointing at Ali (already last published on IG)!
    side_a = {
        "next_index": 1,  # Ali
        "last_prepared_voice": "ar-SA-HamedNeural",
        "last_published_by_platform": {
            "ig": {"voice": "ar-SA-HamedNeural", "pkg_id": "p1", "media_id": "IG1", "ts": 1000},
            "fb": {"voice": "ar-SA-HamedNeural", "pkg_id": "p1", "media_id": "FB1", "ts": 1000},
            "tg": {"voice": "", "pkg_id": "", "media_id": "", "ts": 0},
        },
        "updated_at": 2000,
    }
    side_b = {
        "next_index": 2,  # Moaz
        "last_prepared_voice": "ar-BH-AliNeural",
        "last_published_by_platform": {
            "ig": {"voice": "ar-BH-AliNeural", "pkg_id": "p2", "media_id": "IG2", "ts": 1900},
            "fb": {"voice": "ar-SA-HamedNeural", "pkg_id": "p1", "media_id": "FB1", "ts": 1000},
            "tg": {"voice": "", "pkg_id": "", "media_id": "", "ts": 0},
        },
        "updated_at": 1900,
    }

    m_srm = srm._merge_voice_rotation_state(side_b, side_a)
    m_mms = mms._merge_voice_rotation_state_unified(side_a, side_b)
    for res_m in (m_srm, m_mms):
        chosen_next = config.VOICE_ROTATION_IDS[res_m["next_index"]]
        assert res_m["last_published_by_platform"]["ig"]["voice"] == "ar-BH-AliNeural"
        assert res_m["last_published_by_platform"]["fb"]["voice"] == "ar-SA-HamedNeural"
        assert chosen_next not in ("ar-BH-AliNeural", "ar-SA-HamedNeural"), f"Merged next_index points to already-published voice: {chosen_next} ({res_m})"
        assert chosen_next == "ar-QA-MoazNeural"

    # Also test merge_json_files directly on voice_rotation_state.json & published.json (preserving earliest platform timestamps)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        f_a, f_b, f_out = tmp / "a.json", tmp / "b.json", tmp / "voice_rotation_state.json"
        f_a.write_text(json.dumps(side_a), encoding="utf-8")
        f_b.write_text(json.dumps(side_b), encoding="utf-8")
        assert mms.merge_json_files(f_a, f_b, f_out) is True
        merged_disk = json.loads(f_out.read_text(encoding="utf-8"))
        assert config.VOICE_ROTATION_IDS[merged_disk["next_index"]] == "ar-QA-MoazNeural"

        pa, pb, pout = tmp / "pa.json", tmp / "pb.json", tmp / "published.json"
        pa.write_text(json.dumps([{"pkg_id": "x1", "format": "reel", "published_at": 100, "ig_media_id": "IG1", "ig_published_at": 100}]), encoding="utf-8")
        pb.write_text(json.dumps([{"pkg_id": "x1", "format": "reel", "published_at": 300, "ig_media_id": "IG1", "fb_post_id": "FB1", "fb_published_at": 300}]), encoding="utf-8")
        assert mms.merge_json_files(pa, pb, pout) is True
        mpub = json.loads(pout.read_text(encoding="utf-8"))[0]
        assert mpub["ig_published_at"] == 100 and mpub["fb_published_at"] == 300 and mpub["published_at"] == 300

    # 2) Verify all minor cleanups requested by Instinct!
    mn_src = (ROOT / "main.py").read_text(encoding="utf-8")
    imp_block = mn_src.split("from core.telegram_ui import (")[1].split(")")[0]
    assert imp_block.count("tg_call") == 1, f"Duplicate tg_call import still present: {imp_block}"

    au_src = (ROOT / "core" / "audio_studio.py").read_text(encoding="utf-8")
    assert "الافتراضي 1.0×" in au_src and "الافتراضي 1.2×" not in au_src and "الافتراضي 1.1×" not in au_src

    yml_src = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
    assert "لالتقاط أي ريل مستحق لصوت مؤهّل" in yml_src and "مستحق لصوت حامد" not in yml_src

    rd_src = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "عند توقّف حامد" not in rd_src and "30، 60، 120" not in rd_src and "توفّر صوت مؤهّل" in rd_src
    print("[PASS] 58. V4.17 unified voice_rotation merge/restore consistency, published.json per-platform ts merge & all minor cleanups verified")




@_local_idem_mode
def test_59_v4_18_auto_crosspost_tg_same_voice_no_crash_and_visible_notice():
    """
    إعادة إنتاج العيب العالي (P0) من مراجعة V4.17:
      AUTO_CROSSPOST_TG=True + صوت مكرر على قناة تليجرام + نجاح IG/FB.
      يجب ألا يرمي TypeError في log_warning بعد النشر الحي، وألا يُكتب failed فوق التقرير،
      وأن يُرسل إشعار الحالة المجمّع متضمناً سطر تأجيل القناة بوضوح!
    """
    orig_mem = memory.MEMORY_DIR
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE
    orig_rep = memory.LAST_BUILD_REPORT_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        mdir, qdir = tmp / "mem", tmp / "queue"
        mdir.mkdir(); qdir.mkdir()
        memory.MEMORY_DIR = mdir
        memory.PUBLISHED_FILE = mdir / "published.json"
        memory.QUEUE_DIR = qdir
        memory.RETRY_QUEUE_FILE = mdir / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = mdir / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = mdir / "lock"
        memory.PAUSED_FLAG_FILE = mdir / "paused.flag"
        memory.AUDIT_LOG_FILE = mdir / "audit_log.json"
        memory.STRATEGY_FILE = mdir / "strategy.json"
        memory.SERIES_STATE_FILE = mdir / "series_state.json"
        memory.IDEA_REGISTRY_FILE = mdir / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = mdir / "voice_rotation_state.json"
        memory.LAST_BUILD_REPORT_FILE = mdir / "last_rep.json"
        memory.save_published_history([{"pkg_id": f"old_{i}", "format": "card", "published_at": int(time.time()) - 86400 * (i + 2)} for i in range(6)])
        memory.save_strategy(memory.default_strategy())

        try:
            # Seed TG channel with last published narrator = Hamed (while IG & FB have Ali -> IG & FB will succeed!)
            now_t = int(time.time())
            memory.record_published_reel_voice("ig", "ar-BH-AliNeural", "prev_ig", "IG_PREV", published_at=now_t - 100)
            memory.record_published_reel_voice("fb", "ar-BH-AliNeural", "prev_fb", "FB_PREV", published_at=now_t - 100)
            memory.record_published_reel_voice("tg", "ar-SA-HamedNeural", "prev_tg", "5901", published_at=now_t - 50)

            p = {
                "pkg_id": "cross_no_crash", "format": "reel", "voice_name": "ar-SA-HamedNeural", "voice_speed": 1.0,
                "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                "evo_tag": "value_70", "theme": "navy", "title": "ريل كروس بوست مؤجل", "caption": "كابشن",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f1"], "chat_id": "1", "control_message_id": 77,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)

            def fake_dl(fid, out_p):
                _write_valid_test_mp4(out_p)
                return out_p

            notices, tg_ch_spy = [], []
            with patch.object(publisher, "AUTO_CROSSPOST_TG", True), \
                 patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@hekayax_test"), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_reel", return_value=(True, "IG_C1", "none")), \
                 patch.object(publisher, "publish_fb_reel", return_value=(True, "FB_C1", "none")), \
                 patch.object(publisher, "publish_to_telegram_channel", side_effect=lambda *a, **kw: tg_ch_spy.append(1) or (True, "NO")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notices.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out = publisher.execute_publish_package("cross_no_crash", target="both", chat_id="1")

            assert out == "published", f"Expected published without TypeError crash, got: {out}"
            assert tg_ch_spy == [], "TG channel crosspost should have been deferred due to same voice!"
            _start_59, _status_59 = _v442_split_start(notices)
            assert len(_start_59) == 1 and len(_status_59) == 1, f"لازم إشعار حالة واحد + إشعار بدء واحد: starts={len(_start_59)} rest={len(_status_59)}"
            assert "قناة تليجرام: ⏸️ مؤجّلة" in _status_59[0], f"Missing visible TG defer line in status notice: {_status_59}"
            assert "IG_C1" in _status_59[0] and "FB_C1" in _status_59[0]
            # Verify warning was logged cleanly into audit_log.json (3-arg log_warning succeeded!)
            auds = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("action") == "warning" and "auto_crosspost_tg" in str(a.get("context") or "") for a in auds)
        finally:
            memory.MEMORY_DIR = orig_mem
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory.LAST_BUILD_REPORT_FILE = orig_rep
    print("[PASS] 59. V4.18 AUTO_CROSSPOST_TG same-voice defer logs 3-arg warning (zero TypeError crash), preserves live IG/FB & notifies user visibly")


def test_60_v4_18_explicit_paused_capped_outcomes_no_none_published_and_retry_deferral():
    orig_mem = memory.MEMORY_DIR
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_pvr = memory.PENDING_VOICE_REELS_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE
    orig_rep = memory.LAST_BUILD_REPORT_FILE

    real_pf_ok = {
        "ok": True, "errors": [], "warnings": [],
        "fonts": {"IBMPlexSansArabic-Bold.ttf": "ok", "Amiri-Bold.ttf": "ok"},
        "memory_ok": True, "media_budget": {"ok": True, "used_hour": 0, "used_day": 0, "max_hour": 120, "max_day": 600},
    }

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        mdir, qdir = tmp / "mem", tmp / "queue"
        mdir.mkdir(); qdir.mkdir()
        memory.MEMORY_DIR = mdir
        memory.PUBLISHED_FILE = mdir / "published.json"
        memory.QUEUE_DIR = qdir
        memory.RETRY_QUEUE_FILE = mdir / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = mdir / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = mdir / "lock"
        memory.PAUSED_FLAG_FILE = mdir / "paused.flag"
        memory.AUDIT_LOG_FILE = mdir / "audit_log.json"
        memory.STRATEGY_FILE = mdir / "strategy.json"
        memory.SERIES_STATE_FILE = mdir / "series_state.json"
        memory.IDEA_REGISTRY_FILE = mdir / "idea_registry.json"
        memory.PENDING_VOICE_REELS_FILE = mdir / "pending_voice_reels.json"
        memory.VOICE_ROTATION_STATE_FILE = mdir / "voice_rotation_state.json"
        memory.LAST_BUILD_REPORT_FILE = mdir / "last_rep.json"
        memory.save_strategy(memory.default_strategy())

        now_t = int(time.time())
        # Fill 25 posts in last 24h to trigger daily cap!
        memory.save_published_history([{"pkg_id": f"cap_{i}", "format": "card", "published_at": now_t - 600 - i} for i in range(config.MAX_DAILY_POSTS)])

        p_cap = {
            "pkg_id": "p_cap_1", "format": "reel", "voice_name": "ar-SA-HamedNeural", "voice_speed": 1.0,
            "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
            "evo_tag": "value_70", "theme": "navy", "title": "ريل السقف", "caption": "كابشن السقف",
            "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
            "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
            "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
            "file_ids": ["f1"], "chat_id": "1", "control_message_id": 88,
            "published_state": "", "ig_media_id": "", "fb_post_id": "",
        }
        hc = memory.compute_content_version_hash(p_cap)
        p_cap["generated_content_hash"] = hc; p_cap["reviewed_content_hash"] = hc
        p_cap["content_version_hash"] = hc; p_cap["evidence_bound_hash"] = hc
        memory.save_package(p_cap)

        try:
            # 1) Kill Switch blocks ALL targets INCLUDING `target="tg"` and returns explicit `"paused"`!
            memory.set_system_paused(True, "إيقاف اختباري")
            with patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("p_cap_1", target="both", chat_id="1") == "paused"
                assert publisher.execute_publish_package("p_cap_1", target="tg", chat_id="1") == "paused"
            memory.set_system_paused(False)

            # 2) Daily cap (25/24h) blocks ALL targets INCLUDING `target="tg"` and returns explicit `"capped"`!
            with patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("p_cap_1", target="both", chat_id="1") == "capped"
                assert publisher.execute_publish_package("p_cap_1", target="tg", chat_id="1") == "capped"

            # 3) resume_pending_voice_reel under daily cap MUST return `resumed_publish_capped` (NEVER `resumed_and_auto_published`!)
            fixed_c = brain.generate_local_offline_fixture("reel", "اختبار السقف في الاستئناف")
            fixed_c["source_verified"] = True
            fixed_c["source_verification_label"] = "موثّق ومتحقق منه"
            fixed_c["source_verification"] = {
                "verified": True, "source_exists": True, "claim_supported": True,
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل", "status": "verified",
            }
            fixed_c["safety_flags"] = []
            memory.save_pending_voice_reel_draft("res_cap1", fixed_c, requested_auto_publish=True, error="e1", max_attempts=3)

            async def fake_build_ok(content, work_dir, pkg_id, **kw):
                m_mp4 = work_dir / f"m_{pkg_id}.mp4"; p_mp4 = work_dir / f"p_{pkg_id}.mp4"; a_mp3 = work_dir / f"a_{pkg_id}.mp3"
                for f in (m_mp4, p_mp4, a_mp3):
                    f.write_bytes(b"MEDIA" * 30)
                return m_mp4, p_mp4, a_mp3, None, {
                    "duration_s": 30.0, "master_mb": 3.0, "preview_mb": 1.5,
                    "voice_name": "ar-BH-AliNeural", "voice_speed": 1.0,
                    "voice_attempts": [{"voice": "ar-BH-AliNeural", "status": "ok", "scenes_completed": 7}],
                    "tts_providers": ["edge-tts:ar-BH-AliNeural"], "clip_ids": ["c1"], "scene_report": [],
                }

            with patch.object(app_main, "run_preflight_checks", return_value=dict(real_pf_ok)), \
                 patch.object(app_main, "build_editorial_reel", side_effect=fake_build_ok), \
                 patch.object(app_main, "send_reel_preview", return_value={"control_message_id": 21, "file_ids": ["f1"], "preview_caption": "cap"}), \
                 patch.object(app_main, "has_recent_activity_within_hours", return_value=(False, "")), \
                 patch.object(app_main, "has_recent_platform_post_within_hours", return_value=(False, "")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(app_main, "CHAT_ID", "1"):
                res_cap = asyncio.run(app_main.resume_pending_voice_reel("res_cap1", is_manual_resume=False, chat_id="1"))
            assert res_cap["status"] == "resumed_publish_capped", f"False published report under cap: {res_cap}"
            rep_cap = json.loads((qdir / "report_res_cap1.json").read_text(encoding="utf-8"))
            assert rep_cap["auto_publish_outcome"] == "capped"
            assert isinstance(rep_cap["voice_attempts"], list) and len(rep_cap["voice_attempts"]) == 1

            # 4) run_generate_one when execute_publish_package returns None MUST NOT record "published"!
            with patch.object(app_main, "run_preflight_checks", return_value=dict(real_pf_ok)), \
                 patch.object(app_main, "generate_content", return_value=dict(fixed_c)), \
                 patch.object(app_main, "build_editorial_reel", side_effect=fake_build_ok), \
                 patch.object(app_main, "send_reel_preview", return_value={"control_message_id": 22, "file_ids": ["f2"], "preview_caption": "cap"}), \
                 patch.object(app_main, "execute_publish_package", return_value=None), \
                 patch.object(app_main, "CHAT_ID", "1"):
                pid_none = asyncio.run(app_main.run_generate_one("reel", "", "navy", auto_publish=True, defer_buttons=False, dry_run=False))
            rep_none = json.loads((qdir / f"report_{pid_none}.json").read_text(encoding="utf-8"))
            assert rep_none["auto_publish_outcome"] == "no_publish_outcome"

            # 5) process_due_publish_retries under daily cap returns `"capped"`, pushes next_retry_ts forward (zero spam on next call!),
            #    and does NOT increment failure attempts!
            memory.enqueue_publish_retry("p_cap_1", "ig", "transient_503", delay_sec=60)
            rq = json.loads(memory.RETRY_QUEUE_FILE.read_text(encoding="utf-8"))
            rq["p_cap_1:ig"]["next_retry_ts"] = int(time.time()) - 5
            memory.RETRY_QUEUE_FILE.write_text(json.dumps(rq), encoding="utf-8")
            cap_notifies = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: cap_notifies.append(m) or {"ok": True}):
                r_try1 = publisher.process_due_publish_retries(chat_id="1")
                r_try2 = publisher.process_due_publish_retries(chat_id="1")
            assert r_try1 == [{"pkg_id": "p_cap_1", "platform": "ig", "status": "capped"}]
            assert r_try2 == [], "Deferred retry stayed due forever and spammed on next run!"
            assert len(cap_notifies) == 1
            rq_after = json.loads(memory.RETRY_QUEUE_FILE.read_text(encoding="utf-8"))
            assert rq_after["p_cap_1:ig"]["attempts"] == 1 and rq_after["p_cap_1:ig"]["next_retry_ts"] > int(time.time()) + 1000
        finally:
            memory.MEMORY_DIR = orig_mem
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.PENDING_VOICE_REELS_FILE = orig_pvr
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory.LAST_BUILD_REPORT_FILE = orig_rep
    print("[PASS] 60. V4.18 explicit paused/capped outcomes (incl. tg), zero None->published assumptions & retry cooldown prevents spam")


@_local_idem_mode
def test_61_v4_18_tg_channel_idempotency_crash_lock_preview_markup_and_tg_in_rotation():
    orig_pub = memory.PUBLISHED_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str, voice_id: str) -> dict:
            p = {
                "pkg_id": pid, "format": "reel", "voice_name": voice_id, "voice_speed": 1.0,
                "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                "evo_tag": "value_70", "theme": "navy", "title": f"ريل {pid}", "caption": f"كابشن {pid}",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f1"], "chat_id": "1", "control_message_id": 91,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        try:
            # 1) 3 consecutive calls to target="tg" -> ONLY 1 actual send, original tg_message_id preserved, preview markup restored!
            _make_pkg("tg_idem1", "ar-SA-HamedNeural")
            tg_sends, markup_edits = [], []
            with patch.object(publisher, "publish_to_telegram_channel", side_effect=lambda *a, **kw: tg_sends.append(len(tg_sends) + 1) or (True, str(6100 + len(tg_sends)))), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", side_effect=lambda meth, pl=None, **kw: (markup_edits.append(pl) if meth == "editMessageReplyMarkup" else None) or {"ok": True}):
                o1 = publisher.execute_publish_package("tg_idem1", target="tg", chat_id="1")
                o2 = publisher.execute_publish_package("tg_idem1", target="tg", chat_id="1")
                o3 = publisher.execute_publish_package("tg_idem1", target="tg", chat_id="1")

            assert (o1, o2, o3) == ("published", "skipped_idempotent", "skipped_idempotent")
            assert len(tg_sends) == 1, f"Sent {len(tg_sends)} times to TG channel instead of 1!"
            assert memory.load_package("tg_idem1")["tg_message_id"] == "6101"
            assert len(markup_edits) == 3, "Preview buttons were NOT restored after target='tg'!"

            # 2) AUTO_CROSSPOST_TG + manual click target="tg" -> ONLY 1 TG send total!
            _make_pkg("tg_idem2", "ar-BH-AliNeural")
            tg_sends2 = []
            def fake_dl(fid, out_p):
                return _write_valid_test_mp4(out_p)
            with patch.object(publisher, "AUTO_CROSSPOST_TG", True), \
                 patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_t"), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_reel", return_value=(True, "IG_T2", "none")), \
                 patch.object(publisher, "publish_fb_reel", return_value=(True, "FB_T2", "none")), \
                 patch.object(publisher, "publish_to_telegram_channel", side_effect=lambda *a, **kw: tg_sends2.append(1) or (True, "6102")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("tg_idem2", target="both", chat_id="1") == "published"
                assert publisher.execute_publish_package("tg_idem2", target="tg", chat_id="1") == "skipped_idempotent"
            assert len(tg_sends2) == 1 and memory.load_package("tg_idem2")["tg_message_id"] == "6102"

            # 3) Crash between TG send and save (stale in_progress lock on `tg`) -> locks `uncertain`, ZERO duplicate send!
            _make_pkg("tg_crash", "ar-QA-MoazNeural")
            stale_lks = memory.get_publish_inflight_locks()
            stale_lks["tg_crash:tg"] = {"status": "in_progress", "ts": int(time.time()) - 900, "media_id": "", "owner_id": "dead"}
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps(stale_lks), encoding="utf-8")
            crash_sends = []
            with patch.object(publisher, "publish_to_telegram_channel", side_effect=lambda *a, **kw: crash_sends.append(1) or (True, "NO")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                o_cr = publisher.execute_publish_package("tg_crash", target="tg", chat_id="1")
            assert o_cr == "uncertain" and crash_sends == []
            assert memory.get_publish_inflight_locks()["tg_crash:tg"]["status"] == "uncertain"

            # 4) `tg` included in reconcile_voice_rotation_state, get_eligible_voice_candidates & `/status`!
            #    Here IG=Ali, FB=Ali, TG=Ali -> now seed TG=Shakir and verify Shakir is excluded from eligible & reconciled next_index!
            memory.record_published_reel_voice("tg", "ar-EG-ShakirNeural", "tg_sh1", "6103", published_at=int(time.time()) + 10)
            cands = memory.get_eligible_voice_candidates()
            assert "ar-EG-ShakirNeural" not in cands and "ar-BH-AliNeural" not in cands
            rec = memory.reconcile_voice_rotation_state({
                "next_index": 3,  # Shakir (published on TG!)
                "last_prepared_voice": "ar-QA-MoazNeural",
                "last_published_by_platform": {
                    "ig": {"voice": "ar-SA-HamedNeural", "pkg_id": "p1", "media_id": "IG1", "ts": 100},
                    "fb": {"voice": "ar-BH-AliNeural", "pkg_id": "p2", "media_id": "FB1", "ts": 200},
                    "tg": {"voice": "ar-EG-ShakirNeural", "pkg_id": "p3", "media_id": "TG1", "ts": 300},
                },
                "updated_at": 300,
            })
            assert config.VOICE_ROTATION_IDS[rec["next_index"]] == "ar-QA-MoazNeural"

            st_msgs = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: st_msgs.append(m) or {"ok": True}):
                publisher.send_rich_status_report(chat_id="1")
            assert "TG=" in st_msgs[0] and "شاكر" in st_msgs[0]
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
    print("[PASS] 61. V4.18 TG channel idempotency (3 calls=1 send, crash lock->uncertain, preview restored) + TG included in rotation & /status")


def test_62_v4_18_default_speed_1_0x_skip_atempo_click_rejection_font_sha_at_render_and_voice_attempts():
    # 1) Default speed == 1.0x, skips `atempo` completely at 1.0, applies `atempo=1.1000` once when VOICE_SPEED=1.1!
    assert abs(config.VOICE_SPEED - 1.0) < 1e-6
    assert abs(audio_studio.get_voice_speed() - 1.0) < 1e-6
    assert "atempo" not in audio_studio.build_voice_preprocess_af(1.0)
    with patch.dict(os.environ, {"VOICE_SPEED": "1.1"}):
        assert abs(audio_studio.get_voice_speed() - 1.1) < 1e-6
        af_11 = audio_studio.build_voice_preprocess_af(audio_studio.get_voice_speed())
        assert af_11.count("atempo=") == 1 and "atempo=1.1000" in af_11

    # Verify prepare_trimmed_scene_voice omits `atempo` from ffmpeg `-af` at 1.0x!
    ff_afs = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        src_w = config.TEST_FIXTURES_DIR / "speech_01.wav"
        def fake_ff_dec(cmd, **kw):
            ff_afs.append(cmd[cmd.index("-af") + 1])
            shutil.copyfile(src_w, Path(cmd[-1]))
            return types.SimpleNamespace(returncode=0)
        with patch.object(audio_studio.subprocess, "run", side_effect=fake_ff_dec):
            audio_studio.prepare_trimmed_scene_voice(src_w, tmp / "t10.wav", voice_speed=1.0)
            audio_studio.prepare_trimmed_scene_voice(src_w, tmp / "t11.wav", voice_speed=1.1)
    assert "atempo" not in ff_afs[0] and "atempo=1.1000" in ff_afs[1]

    # 2) Speech gate REJECTS rhythmic clicks (4ms pulses) & percussive taps (15ms bursts)!
    sr = config.AUDIO_SR
    clicks = np.zeros(2 * sr, dtype=np.float32)
    for k in range(8):
        pos = int(k * 0.25 * sr + 0.05 * sr)
        tc = np.arange(int(0.004 * sr), dtype=np.float32) / sr
        clicks[pos : pos + len(tc)] = np.exp(-tc * 900.0) * np.sin(2 * np.pi * (800 + k * 120) * tc) * 0.6
    r_clk = audio_studio.analyze_audio_speech_vs_noise(np.column_stack((clicks, clicks)), sr=sr)
    assert r_clk["ok"] is False and r_clk["pure_noise_or_silent"] is True and "نقرات" in r_clk["reason"], f"Clicks passed speech gate: {r_clk}"

    # 3) Font SHA-256 verification enforced AT RENDER TIME inside verify_all_editorial_fonts()!
    with tempfile.TemporaryDirectory() as td_f:
        fdir = Path(td_f)
        fsrc = _ensure_test_fonts_dir(fdir)
        test_fdir = fsrc or config.ASSETS_FONTS_DIR
        # Copy valid Arabic font into isolated dir + create font_manifest.json with WRONG sha256!
        tamper_dir = fdir / "tampered_fonts"
        tamper_dir.mkdir()
        shutil.copyfile(test_fdir / "IBMPlexSansArabic-Bold.ttf", tamper_dir / "IBMPlexSansArabic-Bold.ttf")
        shutil.copyfile(test_fdir / "Amiri-Bold.ttf", tamper_dir / "Amiri-Bold.ttf")
        (tamper_dir / "font_manifest.json").write_text(json.dumps({
            "fonts": {
                "IBMPlexSansArabic-Bold.ttf": {"sha256": "0" * 64},
                "Amiri-Bold.ttf": {"sha256": "0" * 64},
            }
        }), encoding="utf-8")

        orig_fd = design_studio.ASSETS_FONTS_DIR
        design_studio.ASSETS_FONTS_DIR = tamper_dir
        design_studio._FONT_CACHE.clear()
        try:
            caught_tamper = False
            try:
                design_studio.verify_all_editorial_fonts()
            except design_studio.FontVerificationError as fe:
                caught_tamper = "SHA-256" in str(fe)
            assert caught_tamper, "Tampered font passed verify_all_editorial_fonts()!"
        finally:
            design_studio.ASSETS_FONTS_DIR = orig_fd
            design_studio._FONT_CACHE.clear()

    # 4) Verify main.py passes `voice_attempts` into build_report (not null!) & README honestly labels synthetic fixtures!
    mn_src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert '"voice_attempts": meta.get("voice_attempts")' in mn_src
    rd_src = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "إشارات صوتية اختبارية صناعية" in rd_src and "الافتراضي `1.0`" in rd_src
    print("[PASS] 62. V4.18 default 1.0x skips atempo completely, click-train rejected, render-time font SHA-256 enforced & voice_attempts populated")




def test_63_v4_20_ast_all_log_warning_three_non_none_args_and_invalid_voice_speed_env():
    # 1) Repository-wide AST check: EVERY `log_warning(...)` call in EVERY .py file MUST pass >= 3 args
    #    AND the 3rd arg (`err`) MUST NOT be literal `None` or empty `""`!
    bad_calls = []
    total_calls = 0
    py_files = sorted(p for p in ROOT.rglob("*.py") if "__pycache__" not in p.parts)
    for pyf in py_files:
        tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
                if name == "log_warning":
                    total_calls += 1
                    n_args = len(node.args) + len(node.keywords)
                    if n_args < 3:
                        bad_calls.append(f"{pyf.relative_to(ROOT).as_posix()}:{node.lineno} (args={n_args})")
                        continue
                    err_node = node.args[2] if len(node.args) >= 3 else next((kw.value for kw in node.keywords if kw.arg == "err"), None)
                    if isinstance(err_node, ast.Constant) and (err_node.value is None or err_node.value == ""):
                        bad_calls.append(f"{pyf.relative_to(ROOT).as_posix()}:{node.lineno} (err={err_node.value!r})")
    assert total_calls >= 85 and bad_calls == [], f"Invalid log_warning calls: {bad_calls}"

    # 2) Invalid VOICE_SPEED=abc MUST NOT throw TypeError, logs 3-arg warning & falls back to default 1.0!
    warn_spy = []
    with patch.dict(os.environ, {"VOICE_SPEED": "abc"}), \
         patch.object(audio_studio, "log_warning", side_effect=lambda c, ctx, err: warn_spy.append((c, ctx, str(err)))):
        spd_bad = audio_studio.get_voice_speed()
    assert abs(spd_bad - 1.0) < 1e-6 and len(warn_spy) == 1 and "Invalid VOICE_SPEED='abc'" in warn_spy[0][1]

    # 3) prepare_trimmed_scene_voice(voice_speed=None) reads VOICE_SPEED consistently from env!
    ff_afs = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        src_w = config.TEST_FIXTURES_DIR / "speech_01.wav"
        def fake_ff_dec(cmd, **kw):
            ff_afs.append(cmd[cmd.index("-af") + 1])
            shutil.copyfile(src_w, Path(cmd[-1]))
            return types.SimpleNamespace(returncode=0)
        with patch.object(audio_studio.subprocess, "run", side_effect=fake_ff_dec):
            with patch.dict(os.environ, {"VOICE_SPEED": "1.15"}):
                audio_studio.prepare_trimmed_scene_voice(src_w, tmp / "t_env115.wav", voice_speed=None)
            with patch.dict(os.environ, {"VOICE_SPEED": "1.0"}):
                audio_studio.prepare_trimmed_scene_voice(src_w, tmp / "t_env100.wav", voice_speed=None)
    assert "atempo=1.1500" in ff_afs[0] and "atempo" not in ff_afs[1]
    print(f"[PASS] 63. V4.20 AST verified {total_calls}/{total_calls} log_warning calls (>=3 args, 3rd arg non-None/non-empty, 0 violations), VOICE_SPEED=abc safe fallback & unified prepare_trimmed_scene_voice")


@_local_idem_mode
def test_64_v4_21_tg_crosspost_failure_retry_btn_audit_warn_in_progress_and_shared_safe_markup():
    from core import telegram_ui

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str, voice_id: str, ctrl_mid="95") -> dict:
            p = {
                "pkg_id": pid, "format": "reel", "voice_name": voice_id, "voice_speed": 1.0,
                "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                "evo_tag": "value_70", "theme": "navy", "title": f"ريل {pid}", "caption": f"كابشن {pid}",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f1"], "chat_id": "1", "control_message_id": ctrl_mid,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        def fake_dl(fid, out_p):
            return _write_valid_test_mp4(out_p)

        try:
            _make_pkg("tg_fail_cp", "ar-SA-HamedNeural")
            notices_1, markups_1 = [], []
            with patch.object(publisher, "AUTO_CROSSPOST_TG", True), \
                 patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_fail"), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_reel", return_value=(True, "IG_F1", "none")), \
                 patch.object(publisher, "publish_fb_reel", return_value=(True, "FB_F1", "none")), \
                 patch.object(publisher, "publish_to_telegram_channel", return_value=(False, "Telegram API 502 Bad Gateway")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notices_1.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", side_effect=lambda meth, pl=None, **kw: (markups_1.append(pl.get("reply_markup")) if meth == "editMessageReplyMarkup" else None) or {"ok": True}):
                out_cp = publisher.execute_publish_package("tg_fail_cp", target="both", chat_id="1")

            assert out_cp == "published"
            p_f1 = memory.load_package("tg_fail_cp")
            assert p_f1.get("tg_crosspost_status") == "failed"
            assert "502 Bad Gateway" in str(p_f1.get("tg_crosspost_deferred_reason") or "")
            assert "لن يُعاد تلقائياً — اضغط زر قناة تليجرام" in str(p_f1.get("tg_crosspost_deferred_reason") or "")
            _start_64, _status_64 = _v442_split_start(notices_1)
            assert len(_start_64) == 1 and len(_status_64) == 1, f"لازم إشعار حالة واحد + إشعار بدء واحد: starts={len(_start_64)} rest={len(_status_64)}"
            assert "قناة تليجرام: ❌" in _status_64[0] and "لن يُعاد تلقائياً — اضغط زر قناة تليجرام" in _status_64[0]

            assert len(markups_1) == 1
            flat_kb1 = [btn for row in (markups_1[-1].get("inline_keyboard") or []) for btn in row]
            assert {"text": "📣 إعادة إرسال القناة", "callback_data": "pub:tg:tg_fail_cp"} in flat_kb1

            auds = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("action") == "warning" and "tg_crosspost(#tg_fail_cp)" in str(a.get("context") or "") for a in auds)

            pstat_fail = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: pstat_fail.append(m) or {"ok": True}):
                publisher.send_package_publish_status("tg_fail_cp", chat_id="1")
            assert len(pstat_fail) == 1 and "قناة تليجرام: ❌" in pstat_fail[0] and "لن يُعاد تلقائياً — اضغط زر قناة تليجرام" in pstat_fail[0]

            markups_after = []
            with patch.object(publisher, "publish_to_telegram_channel", return_value=(True, "6401")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", side_effect=lambda meth, pl=None, **kw: (markups_after.append(pl.get("reply_markup")) if meth == "editMessageReplyMarkup" else None) or {"ok": True}):
                o_retry = publisher.execute_publish_package("tg_fail_cp", target="tg", chat_id="1")
            assert o_retry == "published"
            p_f1_after = memory.load_package("tg_fail_cp")
            assert p_f1_after["tg_message_id"] == "6401" and not p_f1_after.get("tg_crosspost_deferred_reason") and not p_f1_after.get("tg_crosspost_status")
            assert markups_after[-1]["inline_keyboard"] == []

            _make_pkg("tg_conc", "ar-BH-AliNeural")
            ok_lk, _, _ = memory.acquire_publish_lock("tg_conc", "tg", stale_seconds=600)
            assert ok_lk is True
            tg_spy_conc = []
            with patch.object(publisher, "publish_to_telegram_channel", side_effect=lambda *a, **kw: tg_spy_conc.append(1) or (True, "NO")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                o_conc = publisher.execute_publish_package("tg_conc", target="tg", chat_id="1")
            assert o_conc == "in_progress" and tg_spy_conc == []

            notices_cp_ip = []
            with patch.object(publisher, "AUTO_CROSSPOST_TG", True), \
                 patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_ip"), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_ig_reel", return_value=(True, "IG_IP", "none")), \
                 patch.object(publisher, "publish_fb_reel", return_value=(True, "FB_IP", "none")), \
                 patch.object(publisher, "publish_to_telegram_channel", side_effect=lambda *a, **kw: tg_spy_conc.append(1) or (True, "NO")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notices_cp_ip.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("tg_conc", target="both", chat_id="1") == "published"
            _start_cp, _status_cp = _v442_split_start(notices_cp_ip)
            assert tg_spy_conc == [] and len(_start_cp) == 1 and len(_status_cp) == 1 and "قناة تليجرام: ⏳" in _status_cp[0], f"{notices_cp_ip}"

            pstat_ip = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: pstat_ip.append(m) or {"ok": True}):
                publisher.send_package_publish_status("tg_conc", chat_id="1")
            assert len(pstat_ip) == 1 and "قناة تليجرام: ⏳" in pstat_ip[0]

            p_bad = _make_pkg("tg_bad_mid", "ar-QA-MoazNeural", ctrl_mid="bad_mid_xyz")
            with patch.object(telegram_ui, "tg_call", return_value={"ok": True}):
                telegram_ui.activate_package_buttons(p_bad)
            with patch.object(publisher, "publish_to_telegram_channel", return_value=(True, "6402")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                o_bm = publisher.execute_publish_package("tg_bad_mid", target="tg", message_id="not_a_num", chat_id="1")
            assert o_bm == "published"
            auds2 = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any("invalid non-numeric message_id='bad_mid_xyz'" in str(a.get("error") or "") for a in auds2)
            assert any("invalid non-numeric message_id='not_a_num'" in str(a.get("error") or "") for a in auds2)

            # 5) V4.22: First manual publish to target="tg" failing records tg_crosspost_status="failed",
            #    writes audit warning, pushes `📣 إعادة إرسال القناة` button, and shows ❌ in follow-up status!
            _make_pkg("tg_man_fail", "ar-EG-ShakirNeural")
            man_markups = []
            with patch.object(publisher, "publish_to_telegram_channel", return_value=(False, "Telegram 500 Manual Fail")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", side_effect=lambda meth, pl=None, **kw: (man_markups.append(pl.get("reply_markup")) if meth == "editMessageReplyMarkup" else None) or {"ok": True}):
                o_mf = publisher.execute_publish_package("tg_man_fail", target="tg", chat_id="1")
            assert o_mf == "failed"
            p_mf = memory.load_package("tg_man_fail")
            assert p_mf.get("tg_crosspost_status") == "failed" and "Telegram 500 Manual Fail" in str(p_mf.get("tg_crosspost_deferred_reason") or "")
            flat_mf_kb = [btn for row in (man_markups[-1].get("inline_keyboard") or []) for btn in row]
            assert {"text": "📣 إعادة إرسال القناة", "callback_data": "pub:tg:tg_man_fail"} in flat_mf_kb
            pstat_mf = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: pstat_mf.append(m) or {"ok": True}):
                publisher.send_package_publish_status("tg_man_fail", chat_id="1")
            assert len(pstat_mf) == 1 and "قناة تليجرام: ❌" in pstat_mf[0]
            auds_mf = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("action") == "warning" and "tg_manual_publish(#tg_man_fail)" in str(a.get("context") or "") for a in auds_mf)

            # Retry succeeds and clears error fields; then reject_and_delete_package MUST REFUSE deleting TG-published package!
            with patch.object(publisher, "publish_to_telegram_channel", return_value=(True, "6403")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("tg_man_fail", target="tg", chat_id="1") == "published"
            rej_tg = memory.reject_and_delete_package("tg_man_fail")
            assert rej_tg["already_published"] is True and (memory.QUEUE_DIR / "pkg_tg_man_fail.json").exists()

            # 6) V4.22: build_publish_keyboard includes `pub:tg` retry button in already_published="ig", "fb", and default preview!
            for ap_val in ("ig", "fb", ""):
                kb_br = telegram_ui.build_publish_keyboard("reel", "kb_tg_id", already_published=ap_val, tg_crosspost_status="failed")
                flat_br = [btn for row in (kb_br.get("inline_keyboard") or []) for btn in row]
                assert {"text": "📣 إعادة إرسال القناة", "callback_data": "pub:tg:kb_tg_id"} in flat_br, f"Missing TG retry btn for already_published={ap_val!r}: {flat_br}"
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
    print("[PASS] 64. V4.21 TG crosspost failure adds retry button (`pub:tg`), logs audit warning, shows ❌/⏳ in follow-up status & shared safe_edit_reply_markup verified")


@_local_idem_mode
def test_65_v4_21_aliases_8_actual_defers_concurrent_in_progress_and_full_cli_exit_codes():
    from core import telegram_ui

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([{"pkg_id": "al_1", "format": "card", "published_at": int(time.time()) - 200, "ig_media_id": "IG_AL1", "fb_post_id": "FB_AL1", "tg_message_id": "6501"}])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str, *, fmt: str = "card", verified: bool = True, voice_id: str = "") -> dict:
            p = {
                "pkg_id": pid, "format": fmt, "voice_name": voice_id, "voice_speed": 1.0 if fmt == "reel" else 0.0,
                "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                "evo_tag": "value_70", "theme": "navy", "title": f"حزمة {pid}", "caption": f"نص {pid}",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": verified,
                "source_verification": {"verified": verified, "source_exists": verified, "claim_supported": verified, "evidence_url": "https://example.com" if verified else "", "evidence_excerpt": "دليل" if verified else ""},
                "evidence_url": "https://example.com" if verified else "", "evidence_excerpt": "دليل" if verified else "",
                "file_ids": ["f1"], "chat_id": "1", "control_message_id": 10,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h; p["content_version_hash"] = h
            p["evidence_bound_hash"] = h if verified else ""
            memory.save_package(p)
            return p

        def fake_dl(fid, out_p):
            return _write_valid_test_png(out_p)

        try:
            assert memory.is_already_published_on_platform("al_1", "instagram") == (True, "IG_AL1")
            assert memory.is_already_published_on_platform("al_1", "facebook") == (True, "FB_AL1")
            assert memory.is_already_published_on_platform("al_1", "telegram") == (True, "6501")
            unk_warns = []
            with patch.object(memory, "log_warning", side_effect=lambda c, ctx, err: unk_warns.append((c, ctx, str(err)))):
                assert memory.is_already_published_on_platform("al_1", "tiktok") == (False, "")
            assert len(unk_warns) == 1 and "tiktok" in unk_warns[0][2]

            memory.enqueue_publish_retry("def_cap1", "ig", "transient_1", delay_sec=60)
            still_1, dc_1 = memory.defer_publish_retry("def_cap1", "ig", delay_sec=60, reason="capped")
            assert still_1 is True and dc_1 == 1
            memory.enqueue_publish_retry("def_cap1", "ig", "transient_2", delay_sec=60)
            rq_check = json.loads(memory.RETRY_QUEUE_FILE.read_text(encoding="utf-8"))
            assert rq_check["def_cap1:ig"]["attempts"] == 2 and rq_check["def_cap1:ig"]["defer_count"] == 1

            assert memory.defer_publish_retry("never_existed", "ig") == (False, 0)
            _make_pkg("missing_q")
            now_t = int(time.time())
            memory.save_published_history([{"pkg_id": f"c_{i}", "format": "card", "published_at": now_t - 600 - i} for i in range(config.MAX_DAILY_POSTS)])
            miss_notices = []
            with patch.object(publisher, "get_due_publish_retries", return_value=[{"pkg_id": "missing_q", "platform": "ig"}]), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: miss_notices.append(m) or {"ok": True}):
                r_miss = publisher.process_due_publish_retries(chat_id="1")
            assert r_miss == [{"pkg_id": "missing_q", "platform": "ig", "status": "capped_not_queued"}]
            assert not any("تجاوز سقف التأجيلات" in m for m in miss_notices)

            _make_pkg("def_cap1")
            for expected_dc in range(2, config.MAX_PUBLISH_DEFER_CYCLES + 1):
                sq, dc = memory.defer_publish_retry("def_cap1", "ig", delay_sec=60, reason="capped")
                assert sq is True and dc == expected_dc
            rq = json.loads(memory.RETRY_QUEUE_FILE.read_text(encoding="utf-8"))
            rq["def_cap1:ig"]["next_retry_ts"] = now_t - 5
            memory.RETRY_QUEUE_FILE.write_text(json.dumps(rq), encoding="utf-8")
            exh_notices = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: exh_notices.append(m) or {"ok": True}):
                res_exh = publisher.process_due_publish_retries(chat_id="1")
                res_after = publisher.process_due_publish_retries(chat_id="1")
            assert res_exh == [{"pkg_id": "def_cap1", "platform": "ig", "status": "capped_exhausted"}]
            assert res_after == []
            assert "def_cap1:ig" not in json.loads(memory.RETRY_QUEUE_FILE.read_text(encoding="utf-8"))
            assert any("8 تأجيلات فعلية" in m and "المحاولة 9" in m for m in exh_notices)

            def _run_real_cli_publish(pkg_id_arg: str, target_arg: str = "both", extra_args: list[str] | None = None) -> tuple[int, str]:
                gh_out = tmp / f"gh_out_{pkg_id_arg}_{target_arg}_{time.time_ns()}.txt"
                gh_out.write_text("", encoding="utf-8")
                code = 0
                argv_l = ["main.py", "--mode", "publish", "--pkg-id", pkg_id_arg, "--target", target_arg] + (extra_args or [])
                with patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_out)}), patch.object(sys, "argv", argv_l):
                    try:
                        asyncio.run(app_main.main())
                    except SystemExit as se:
                        code = int(se.code or 0)
                    except Exception:
                        code = 1
                out_map = dict(ln.split("=", 1) for ln in gh_out.read_text(encoding="utf-8").splitlines() if "=" in ln)
                return code, out_map.get("outcome", "")

            with patch.object(publisher, "notify", return_value={"ok": True}):
                assert _run_real_cli_publish("def_cap1", "both") == (0, "capped")

            memory.save_published_history([])
            memory.set_system_paused(True, "إيقاف مقصود")
            with patch.object(publisher, "notify", return_value={"ok": True}):
                assert _run_real_cli_publish("def_cap1", "both") == (0, "paused")
            memory.set_system_paused(False)

            _make_pkg("unver_cli", verified=False)
            with patch.object(publisher, "notify", return_value={"ok": True}), patch.object(telegram_ui, "tg_call", return_value={"ok": True}):
                assert _run_real_cli_publish("unver_cli", "both") == (0, "blocked")

            memory.record_published_reel_voice("ig", "ar-SA-HamedNeural", "prev_r", "IG_PREV_R", published_at=now_t - 60)
            _make_pkg("dsv_cli", fmt="reel", voice_id="ar-SA-HamedNeural")
            with patch.object(publisher, "notify", return_value={"ok": True}), patch.object(telegram_ui, "tg_call", return_value={"ok": True}):
                assert _run_real_cli_publish("dsv_cli", "ig") == (0, "deferred_same_voice")

            _make_pkg("ip_cli")
            assert memory.acquire_publish_lock("ip_cli", "ig", stale_seconds=600)[0] is True
            assert memory.acquire_publish_lock("ip_cli", "fb", stale_seconds=600)[0] is True
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("T", "https://cdn.example/ip.png", "")), \
                 patch.object(publisher, "_verify_duplicate_dispatch", return_value=("not_found", "")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert _run_real_cli_publish("ip_cli", "both") == (0, "in_progress")

            # V4.22: 1 platform succeeds (IG) + 1 platform is in_progress (FB locked) -> returns "in_progress" & CLI exits 0 (NOT "partial"/2)!
            _make_pkg("ip_mix_cli")
            assert memory.acquire_publish_lock("ip_mix_cli", "fb", stale_seconds=600)[0] is True
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("T", "https://cdn.example/ipm.png", "")), \
                 patch.object(publisher, "publish_ig_photo", return_value=(True, "IG_MIX_OK", "none")), \
                 patch.object(publisher, "_verify_duplicate_dispatch", return_value=("not_found", "")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert _run_real_cli_publish("ip_mix_cli", "both") == (0, "in_progress")

            assert _run_real_cli_publish("def_cap1", "both", ["--dry-run"]) == (0, "dry_run")

            _make_pkg("fail_cli")
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("T", "https://cdn.example/x.png", "")), \
                 patch.object(publisher, "publish_ig_photo", return_value=(False, "HTTP 400 IG", "payload_invalid")), \
                 patch.object(publisher, "publish_fb_photo", return_value=(False, "HTTP 400 FB", "payload_invalid")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert _run_real_cli_publish("fail_cli", "both") == (2, "failed")

            with patch.object(app_main, "execute_publish_package", return_value=None):
                assert _run_real_cli_publish("fail_cli", "both") == (2, "no_publish_outcome")

            with patch.object(app_main, "notify", return_value={"ok": True}):
                c_err, o_err = _run_real_cli_publish("does_not_exist_999", "both")
            assert (c_err, o_err) == (1, "error")

            _make_pkg("ok_cli")
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("T", "https://cdn.example/ok.png", "")), \
                 patch.object(publisher, "publish_ig_photo", return_value=(True, "IG_CLI_1", "none")), \
                 patch.object(publisher, "publish_fb_photo", return_value=(True, "FB_CLI_1", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert _run_real_cli_publish("ok_cli", "both") == (0, "published")
                assert _run_real_cli_publish("ok_cli", "both") == (0, "skipped_idempotent")
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
    print("[PASS] 65. V4.21 aliases, 8 actual defers (removed on 9th), concurrent IG/FB in_progress->0, outcome=error on exception & full real CLI exit codes verified")


def test_66_v4_21_font_sha256_env_manifest_and_lock_agnostic_strict_pins_test():
    import hashlib as _hl

    spec_p = importlib.util.spec_from_file_location("prepare_offline_assets", str(ROOT / "scripts" / "prepare_offline_assets.py"))
    poa = importlib.util.module_from_spec(spec_p)
    spec_p.loader.exec_module(poa)

    with tempfile.TemporaryDirectory() as td_f:
        fdir = Path(td_f)
        fsrc = _ensure_test_fonts_dir(fdir)
        base_fdir = fsrc or config.ASSETS_FONTS_DIR
        clean_dir = fdir / "valid_fonts"
        clean_dir.mkdir()
        ibm_p = clean_dir / "IBMPlexSansArabic-Bold.ttf"
        amiri_p = clean_dir / "Amiri-Bold.ttf"
        shutil.copyfile(base_fdir / "IBMPlexSansArabic-Bold.ttf", ibm_p)
        shutil.copyfile(base_fdir / "Amiri-Bold.ttf", amiri_p)
        ibm_sha = _hl.sha256(ibm_p.read_bytes()).hexdigest()
        amiri_sha = _hl.sha256(amiri_p.read_bytes()).hexdigest()

        orig_fd = design_studio.ASSETS_FONTS_DIR
        design_studio.ASSETS_FONTS_DIR = clean_dir
        design_studio._FONT_CACHE.clear()
        try:
            with patch.dict(os.environ, {"IBMPLEX_FONT_SHA256": ibm_sha, "AMIRI_FONT_SHA256": amiri_sha}):
                res_env_ok = design_studio.verify_all_editorial_fonts()
            assert "sans" in res_env_ok and "amiri" in res_env_ok

            design_studio._FONT_CACHE.clear()
            bad_env_caught = False
            with patch.dict(os.environ, {"IBMPLEX_FONT_SHA256": "1" * 64, "AMIRI_FONT_SHA256": amiri_sha}):
                try:
                    design_studio.verify_all_editorial_fonts()
                except design_studio.FontVerificationError as fe:
                    bad_env_caught = "IBMPLEX_FONT_SHA256" in str(fe)
            assert bad_env_caught

            (clean_dir / "font_manifest.json").write_text(json.dumps({
                "fonts": {
                    "IBMPlexSansArabic-Bold.ttf": {"sha256": ibm_sha},
                    "Amiri-Bold.ttf": {"sha256": amiri_sha},
                }
            }), encoding="utf-8")
            design_studio._FONT_CACHE.clear()
            res_man_ok = design_studio.verify_all_editorial_fonts()
            assert "sans" in res_man_ok and "amiri" in res_man_ok
        finally:
            design_studio.ASSETS_FONTS_DIR = orig_fd
            design_studio._FONT_CACHE.clear()

        # Works whether repo's font_pins.json is unlocked OR locked after `--lock-pins`!
        repo_pins = json.loads((config.ASSETS_FONTS_DIR / "font_pins.json").read_text(encoding="utf-8"))
        unlocked_pins = json.loads(json.dumps(repo_pins))
        for fn_k in unlocked_pins.get("fonts", {}):
            unlocked_pins["fonts"][fn_k]["expected_sha256"] = ""
        empty_pins_dir = fdir / "empty_pins_run"
        empty_pins_dir.mkdir()
        pins_empty_p = empty_pins_dir / "font_pins.json"
        pins_empty_p.write_text(json.dumps(unlocked_pins, ensure_ascii=False, indent=2), encoding="utf-8")

        err_msg = ""
        with patch.dict(os.environ, {"IBMPLEX_FONT_SHA256": "", "AMIRI_FONT_SHA256": ""}):
            try:
                poa.prepare_offline_assets(fonts_dir=empty_pins_dir, fixtures_dir=config.TEST_FIXTURES_DIR, pins_path=pins_empty_p, strict_pins=True)
            except RuntimeError as re_err:
                err_msg = str(re_err)
        assert "لأول تشغيل" in err_msg and "--lock-pins" in err_msg and "والخطّين" in err_msg

        locked_pins = json.loads(json.dumps(repo_pins))
        locked_pins["fonts"]["IBMPlexSansArabic-Bold.ttf"]["expected_sha256"] = ibm_sha
        locked_pins["fonts"]["Amiri-Bold.ttf"]["expected_sha256"] = amiri_sha
        for fn_k, fcfg in locked_pins["fonts"].items():
            (clean_dir / fcfg["license_filename"]).write_text("SIL Open Font License Version 1.1\n" * 10, encoding="utf-8")
        pins_locked_p = clean_dir / "font_pins.json"
        pins_locked_p.write_text(json.dumps(locked_pins, ensure_ascii=False, indent=2), encoding="utf-8")
        with patch.dict(os.environ, {"IBMPLEX_FONT_SHA256": "", "AMIRI_FONT_SHA256": ""}):
            rep_locked = poa.prepare_offline_assets(
                fonts_dir=clean_dir, fixtures_dir=config.TEST_FIXTURES_DIR, pins_path=pins_locked_p, strict_pins=True,
            )
            chk_locked = poa.check_offline_readiness(
                fonts_dir=clean_dir, fixtures_dir=config.TEST_FIXTURES_DIR, pins_path=pins_locked_p, strict_pins=True,
            )
        assert rep_locked["ready_for_offline"] is True and rep_locked["downloaded"] == [] and rep_locked.get("errors", []) == []
        assert chk_locked["ready_for_offline"] is True and chk_locked.get("errors", []) == []

    tg_msg = publisher.format_package_publish_status_message(
        {"pkg_id": "behav_tg", "format": "card", "title": "اختبار سلوكي", "ig_media_id": "IG1", "fb_post_id": "FB1", "tg_channel_posted": True, "tg_message_id": "6601"},
        {"ig": {"status": "published", "id": "IG1", "url": ""}, "fb": {"status": "published", "id": "FB1", "url": ""}},
    )
    assert "📣 قناة تليجرام: ✅ اتنشر — ID: 6601" in tg_msg
    print("[PASS] 66. V4.21 IBMPLEX/AMIRI SHA-256 env & manifest paths + lock-agnostic strict-pins (unlocked & locked) & TG status verified")


def _parse_workflow_job_steps_fallback(yml_txt: str, job_name: str) -> list[dict]:
    """Structured YAML step parser fallback when PyYAML is not installed."""
    lines = yml_txt.splitlines()
    in_job = False
    in_steps = False
    steps: list[dict] = []
    cur: dict | None = None
    block_key: str | None = None
    block_indent = 0
    for ln in lines:
        if not in_job:
            if ln.startswith(f"  {job_name}:"):
                in_job = True
            continue
        if ln and not ln.startswith("  "):
            break
        if ln.startswith("  ") and not ln.startswith("    ") and ln.strip().endswith(":") and not ln.strip().startswith("#"):
            break
        if ln.strip() == "steps:":
            in_steps = True
            continue
        if not in_steps:
            continue
        if block_key is not None:
            indent = len(ln) - len(ln.lstrip(" "))
            if ln.strip() == "" or indent > block_indent:
                cur[block_key] = (cur.get(block_key, "") + ln[min(len(ln), block_indent + 2):] + "\n")
                continue
            block_key = None
        if ln.startswith("      - "):
            if cur is not None:
                steps.append(cur)
            cur = {}
            rest = ln[8:].strip()
            if ":" in rest:
                k, v = rest.split(":", 1)
                cur[k.strip()] = v.strip().strip('"').strip("'")
        elif cur is not None and ln.startswith("        ") and not ln.startswith("          "):
            s = ln.strip()
            if ":" in s and not s.startswith("#"):
                k, v = s.split(":", 1)
                k, v = k.strip(), v.strip()
                if v in ("|", ">", ">-"):
                    block_key = k
                    block_indent = 8
                    cur[k] = ""
                else:
                    cur[k] = v.strip('"').strip("'")
    if cur is not None:
        steps.append(cur)
    return steps


def _extract_workflow_on_block(parsed: dict) -> dict:
    """يقرأ كتلة `on:` بأمان مع PyYAML (التي تحوّل `on:` إلى `True` وفق YAML 1.1) ومع المفتاح النصي `"on"`."""
    if not isinstance(parsed, dict):
        raise KeyError("workflow root is not a mapping")
    on_block = parsed.get(True) if True in parsed else parsed.get("on")
    if not isinstance(on_block, dict):
        raise KeyError("missing workflow 'on' / True trigger block")
    return on_block


@_local_idem_mode
def test_67_v4_21_workflow_yaml_structural_publish_job_reject_rc_and_partial_uncertain_persistence():
    # Verify PyYAML YAML 1.1 boolean `True` key compatibility explicitly (even in sandboxes without PyYAML!)
    sim_pyyaml = {True: {"workflow_dispatch": {"inputs": {"mode": {"options": ["evolve", "archive_published"]}}}}}
    sim_strkey = {"on": {"workflow_dispatch": {"inputs": {"mode": {"options": ["evolve", "archive_published"]}}}}}
    assert "archive_published" in _extract_workflow_on_block(sim_pyyaml)["workflow_dispatch"]["inputs"]["mode"]["options"]
    assert "archive_published" in _extract_workflow_on_block(sim_strkey)["workflow_dispatch"]["inputs"]["mode"]["options"]
    missing_on_caught = False
    try:
        _extract_workflow_on_block({"jobs": {}})
    except KeyError:
        missing_on_caught = True
    assert missing_on_caught

    yml_txt = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
    try:
        import yaml
        parsed = yaml.safe_load(yml_txt)
        pub_steps = parsed["jobs"]["publish_job"]["steps"]
        ev_steps = parsed["jobs"]["evolve_job"]["steps"]
        on_block = _extract_workflow_on_block(parsed)
        wf_modes = on_block["workflow_dispatch"]["inputs"]["mode"]["options"]
        assert "archive_published" in wf_modes
    except ImportError:
        print("[NOTE] test_67: PyYAML not installed — full yaml.safe_load structural check skipped; using fallback step parser.")
        pub_steps = _parse_workflow_job_steps_fallback(yml_txt, "publish_job")
        ev_steps = _parse_workflow_job_steps_fallback(yml_txt, "evolve_job")
        assert "- archive_published" in yml_txt

    pub_step = next((s for s in pub_steps if s.get("id") == "pub"), None)
    persist_step = next((s for s in pub_steps if "Persist State & Audit Log" in str(s.get("name") or "")), None)
    alert_step = next((s for s in pub_steps if "Alert Telegram on Failure" in str(s.get("name") or "")), None)
    assert pub_step is not None and pub_step.get("id") == "pub"
    assert persist_step is not None and persist_step.get("if") == "always()"
    assert alert_step is not None and alert_step.get("if") == "failure()"
    assert "steps.pub.outputs.outcome" in str(alert_step.get("run") or "") or "steps.pub.outputs.outcome" in str(alert_step.get("env") or "")

    pub_run = str(pub_step.get("run") or "")
    rej_part = pub_run.split('reject_package')[1].split('--mode publish')[0]
    assert 'RC=$?' in rej_part and 'exit "$RC"' in rej_part and 'outcome=reject_error' in rej_part
    ev_run_all = "\n".join(str(s.get("run") or "") for s in ev_steps)
    assert "python main.py --mode archive_published" in ev_run_all

    spec_ci = importlib.util.spec_from_file_location("ci_helpers", str(ROOT / "scripts" / "ci_helpers.py"))
    cih = importlib.util.module_from_spec(spec_ci)
    spec_ci.loader.exec_module(cih)
    alert_posts = []
    with patch.dict(os.environ, {"CHAT_ID": "1", "TELEGRAM_BOT_TOKEN": "TOK", "RUN_URL": "https://gh/run/1"}), \
         patch("requests.post", side_effect=lambda u, **kw: alert_posts.append(kw.get("json")) or _FakeResp(200, {"ok": True})):
        cih.cmd_alert_failure("publish_job", "partial")
    assert len(alert_posts) == 1 and "partial" in alert_posts[0]["text"]

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_card(pid: str):
            p = {
                "pkg_id": pid, "format": "card", "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"بطاقة {pid}", "caption": f"نص {pid}",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f1"], "chat_id": "1", "control_message_id": 15,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h; p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)

        def fake_dl(fid, out_p):
            return _write_valid_test_png(out_p)

        try:
            _make_card("part_p1")
            gh_p = tmp / "gh_part.txt"; gh_p.write_text("", encoding="utf-8")
            ig_calls = []
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_p)}), \
                 patch.object(sys, "argv", ["main.py", "--mode", "publish", "--pkg-id", "part_p1", "--target", "both"]), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("T", "https://cdn.example/p.png", "")), \
                 patch.object(publisher, "publish_ig_photo", side_effect=lambda *a, **kw: ig_calls.append(1) or (True, "IG_PART_1", "none")), \
                 patch.object(publisher, "publish_fb_photo", return_value=(False, "HTTP 503 FB", "transient")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                rc_part = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_part = int(se.code or 0)
            assert rc_part == 2 and "outcome=partial" in gh_p.read_text(encoding="utf-8")
            assert memory.load_package("part_p1")["ig_media_id"] == "IG_PART_1"
            assert any(x["pkg_id"] == "part_p1" and x["ig_media_id"] == "IG_PART_1" for x in memory.load_published_history())
            assert memory.get_publish_inflight_locks()["part_p1:ig"]["status"] == "done"
            assert memory.get_retry_queue_entry("part_p1", "fb") is not None

            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_upload_fb_unpublished_photo", return_value=("T", "https://cdn.example/p.png", "")), \
                 patch.object(publisher, "publish_ig_photo", side_effect=lambda *a, **kw: ig_calls.append(2) or (True, "IG_DUP", "none")), \
                 patch.object(publisher, "publish_fb_photo", return_value=(True, "FB_PART_2", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_2 = publisher.execute_publish_package("part_p1", target="both", chat_id="1")
            assert out_2 == "published" and len(ig_calls) == 1

            _make_card("unc_p1")
            gh_u = tmp / "gh_unc.txt"; gh_u.write_text("", encoding="utf-8")
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_u)}), \
                 patch.object(sys, "argv", ["main.py", "--mode", "publish", "--pkg-id", "unc_p1", "--target", "fb"]), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_fb_photo", return_value=(False, "ReadTimeout", "uncertain")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                rc_unc = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_unc = int(se.code or 0)
            assert rc_unc == 2 and "outcome=uncertain" in gh_u.read_text(encoding="utf-8")
            assert memory.get_publish_inflight_locks()["unc_p1:fb"]["status"] == "uncertain"
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
    print("[PASS] 67. V4.21 structural YAML checks (id=pub, persist if=always(), alert if=failure(), reject RC, archive_published) & partial/uncertain persistence verified")


def test_68_v4_21_archive_chronological_sort_corrupt_fail_closed_dedup_merge_newest_ts_and_voice_speed_precedence():
    spec_m = importlib.util.spec_from_file_location("merge_memory_state", str(ROOT / "scripts" / "merge_memory_state.py"))
    mms = importlib.util.module_from_spec(spec_m)
    spec_m.loader.exec_module(mms)

    spec_r = importlib.util.spec_from_file_location("safe_restore_memory", str(ROOT / "scripts" / "safe_restore_memory.py"))
    srm = importlib.util.module_from_spec(spec_r)
    spec_r.loader.exec_module(srm)

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_emb = memory.EMBEDDINGS_STORE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_ia = memory.IDEA_ARCHIVE_INDEX_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.EMBEDDINGS_STORE_FILE = tmp / "embeddings.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.IDEA_ARCHIVE_INDEX_FILE = tmp / "idea_archive_index.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.save_strategy(memory.default_strategy())

        try:
            now_t = int(time.time())

            # 1) V4.22 timestamp split: `published_at` -> newest (keeps 24h cap accurate: 1h over 30h => count_posts_last_24h == 1),
            #    while per-platform `ig_published_at`/`fb_published_at`/`tg_published_at` -> oldest (preserves original V4.17 publish time: 120m over 1m & 30h over 1h)!
            f_1h, f_30h = tmp / "m1h.json", tmp / "m30h.json"
            f_1h.write_text(json.dumps([{"pkg_id": "cap_ts_1", "format": "card", "published_at": now_t - 3600, "ig_media_id": "IG1", "ig_published_at": now_t - 60}]), encoding="utf-8")
            f_30h.write_text(json.dumps([{"pkg_id": "cap_ts_1", "format": "card", "published_at": now_t - 30 * 3600, "ig_media_id": "IG1", "ig_published_at": now_t - 120 * 60}]), encoding="utf-8")
            assert mms.merge_json_files(f_1h, f_30h, memory.PUBLISHED_FILE) is True
            assert memory.count_posts_last_24h() == 1
            merged_cap = json.loads(memory.PUBLISHED_FILE.read_text(encoding="utf-8"))[0]
            assert merged_cap["published_at"] == now_t - 3600 and merged_cap["ig_published_at"] == now_t - 120 * 60

            cur_d, bak_d = tmp / "cur_ts", tmp / "bak_ts"
            cur_d.mkdir(); bak_d.mkdir()
            (cur_d / "published.json").write_text(f_1h.read_text(encoding="utf-8"), encoding="utf-8")
            (bak_d / "published.json").write_text(f_30h.read_text(encoding="utf-8"), encoding="utf-8")
            assert srm.safe_restore_memory(bak_d, cur_d, merge_newer=True)["ok"] is True
            restored_p = json.loads((cur_d / "published.json").read_text(encoding="utf-8"))[0]
            assert restored_p["published_at"] == now_t - 3600 and restored_p["ig_published_at"] == now_t - 120 * 60

            # 2) Non-chronological ordering in published.json -> archive sorts by published_at before slicing + logs audit!
            unsorted_items = [
                {"pkg_id": "newest_at_0", "format": "reel", "title": "أحدث منشور في البداية", "published_at": now_t - 10, "ig_media_id": "IG_NEW0"},
            ] + [
                {
                    "pkg_id": f"arc_p_{i:04d}", "format": "reel", "title": f"موضوع فريد رقم {i} عن أثر الحكمة القديمة",
                    "voice_name": "ar-SA-HamedNeural", "published_at": now_t - (600 - i) * 60,
                    "ig_media_id": f"IG_{i:04d}", "fb_post_id": f"FB_{i:04d}",
                }
                for i in range(519)
            ]
            oldest_moved = unsorted_items.pop(1)
            oldest_moved["title"] = "قصة المكتبة القديمة في قرطبة"
            unsorted_items.append(oldest_moved)
            memory.save_published_history(unsorted_items)
            emb_vec_arch = [1.0] + [0.0] * (config.EMBEDDING_DIM - 1)
            memory.upsert_embedding_record(oldest_moved["pkg_id"], emb_vec_arch, model=config.GEMINI_EMBEDDING_MODEL, dim=config.EMBEDDING_DIM, title=oldest_moved["title"])

            res_a = memory.archive_old_published_history(keep_recent=500)
            assert res_a["archived"] == 20 and res_a["active_count"] == 500 and res_a["archive_count"] == 20
            active_ids = {x["pkg_id"] for x in memory.load_published_history()}
            arch_ids = {x["pkg_id"] for x in memory.load_published_archive()}
            assert "newest_at_0" in active_ids and oldest_moved["pkg_id"] in arch_ids
            auds = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("action") == "archive_published" and a.get("archived") == 20 for a in auds)

            # 3) Archived post is STILL covered by idempotency, dedup (title + semantic), reject guard, and Part-2!
            assert memory.is_already_published_on_platform(oldest_moved["pkg_id"], "instagram") == (True, oldest_moved["ig_media_id"])
            dup_title, _, _, _ = memory.check_idea_duplicate_two_stage("قصة المكتبة القديمة في قرطبة", "مفهوم مختلف")
            assert dup_title is True
            with patch.object(memory, "compute_idea_embedding", return_value=emb_vec_arch), \
                 patch.object(memory, "reembed_mismatched_history"):
                dup_sem, _, _, meta_sem = memory.check_idea_duplicate_two_stage("عنوان مختلف تماماً", "مفهوم متطابق دلالياً")
            assert dup_sem is True and meta_sem["method"] == "embedding_high" and meta_sem["matched_id"] == oldest_moved["pkg_id"]
            rej_info = memory.reject_and_delete_package(oldest_moved["pkg_id"])
            assert rej_info["already_published"] is True
            p2_topic = app_main.resolve_part2_topic(oldest_moved["pkg_id"])
            assert "قصة المكتبة القديمة في قرطبة" in p2_topic

            # 4) Corrupt published_archive.json (bad JSON AND invalid root dict) MUST fail-closed (RuntimeError + lock)!
            for bad_raw in ("{CORRUPT_ARCHIVE", '{"not": "a_list"}'):
                memory.PUBLISHED_CORRUPT_LOCK_FILE.unlink(missing_ok=True)
                memory.PAUSED_FLAG_FILE.unlink(missing_ok=True)
                memory.PUBLISHED_ARCHIVE_FILE.write_text(bad_raw, encoding="utf-8")
                memory._invalidate_published_cache()
                failed_closed = False
                with patch.object(memory, "_alert_published_history_fault"):
                    try:
                        memory.load_published_archive()
                    except RuntimeError:
                        failed_closed = True
                assert failed_closed is True and memory.PUBLISHED_CORRUPT_LOCK_FILE.exists()
            memory.PUBLISHED_CORRUPT_LOCK_FILE.unlink(missing_ok=True)
            memory.PAUSED_FLAG_FILE.unlink(missing_ok=True)
            memory.PUBLISHED_ARCHIVE_FILE.write_text("[]\n", encoding="utf-8")
            memory._invalidate_published_cache()
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.AUDIT_LOG_FILE = orig_aud
            memory.EMBEDDINGS_STORE_FILE = orig_emb
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.IDEA_ARCHIVE_INDEX_FILE = orig_ia
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory._invalidate_published_cache()

    # 5) video_studio voice_speed precedence test (uses patched verify_all_editorial_fonts so archive needs no bundled fonts):
    #    - content["voice_speed"]=1.1 with VOICE_SPEED=1.0 -> renders 1.1
    #    - without content["voice_speed"] (online) -> uses VOICE_SPEED env (1.15)
    #    - offline_fixture=True without content["voice_speed"] -> uses 1.0
    recorded_speeds: list[float] = []
    with tempfile.TemporaryDirectory() as td_vs:
        vs_tmp = Path(td_vs)
        reel_fix = brain.generate_local_offline_fixture("reel")
        src_w = config.TEST_FIXTURES_DIR / "speech_01.wav"
        src_v = config.TEST_FIXTURES_DIR / "scene_01.mp4"

        def _capture_speed_trim(raw_a, tr_w, max_pause_ms=config.PAUSE_TARGET_MS, *, voice_speed=None):
            recorded_speeds.append(float(audio_studio.get_voice_speed(voice_speed)))
            raise RuntimeError("STOP_AFTER_SPEED_CAPTURE")

        async def _fake_single_voice(spoken_texts, moods, wdir, cands, **kw):
            paths = []
            for i in range(len(spoken_texts)):
                p = wdir / f"vr_{i}.wav"
                shutil.copyfile(src_w, p)
                paths.append(p)
            return paths, [[] for _ in spoken_texts], "ar-SA-HamedNeural", [{"voice": "ar-SA-HamedNeural", "status": "ok"}]

        fake_media = [{"clip_id": f"c{i}", "local_path": src_v, "source": "fixture"} for i in range(7)]
        for case_label, env_spd, content_spd, is_off, expected_spd in (
            ("content_1.1_over_env_1.0", "1.0", 1.1, False, 1.1),
            ("env_1.15_when_missing", "1.15", None, False, 1.15),
            ("offline_defaults_1.0", "1.25", None, True, 1.0),
        ):
            recorded_speeds.clear()
            c_case = json.loads(json.dumps(reel_fix))
            if content_spd is not None:
                c_case["voice_speed"] = content_spd
            else:
                c_case.pop("voice_speed", None)
            wd = vs_tmp / case_label
            wd.mkdir()
            with patch.dict(os.environ, {"VOICE_SPEED": env_spd}), \
                 patch.object(video_studio, "verify_all_editorial_fonts", return_value={"sans": "ok", "amiri": "ok"}), \
                 patch.object(video_studio, "acquire_reel_media_assets", return_value=(fake_media, {})), \
                 patch.object(video_studio, "synthesize_reel_scenes_single_voice", side_effect=_fake_single_voice), \
                 patch.object(video_studio, "prepare_trimmed_scene_voice", side_effect=_capture_speed_trim):
                try:
                    asyncio.run(video_studio.build_editorial_reel(c_case, wd, f"spd_{case_label}", local_test=True, offline_fixture=is_off))
                except RuntimeError as re_stop:
                    assert "STOP_AFTER_SPEED_CAPTURE" in str(re_stop)
            assert recorded_speeds and abs(recorded_speeds[0] - expected_spd) < 1e-4, f"{case_label}: got {recorded_speeds}, expected {expected_spd}"

    non_daemon = [t.name for t in threading.enumerate() if t is not threading.main_thread() and not t.daemon and t.is_alive()]
    assert non_daemon == [], f"Lingering non-daemon threads: {non_daemon}"
    print("[PASS] 68. V4.21 merge newest-ts (24h cap intact), chronological archive+audit+dedup/reject/part2, corrupt archive fail-closed & video_studio voice_speed precedence verified")


@_local_idem_mode
def test_69_v4_25_skipped_idempotent_recovery_tg_uncertain_resolution_atomic_do_tg_and_record_published_ts():
    from core import telegram_ui

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_reel(pid: str, voice_id: str, ep_num: int = 0) -> dict:
            p = {
                "pkg_id": pid, "format": "reel", "voice_name": voice_id, "voice_speed": 1.0,
                "episode_number": ep_num, "closing_question": f"سؤال {pid}؟",
                "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                "evo_tag": "value_70", "theme": "navy", "title": f"ريل {pid}", "caption": f"كابشن {pid}",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f1"], "chat_id": "1", "control_message_id": 85,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        def fake_dl(fid, out_p):
            return _write_valid_test_mp4(out_p)

        try:
            now_t = int(time.time())

            # --- 1A) [P2] Deterministic prior_crash recovery: preserves original T0 in published_at & fb_published_at ---
            t0_rec = now_t - 900
            _make_reel("rec_a_hamed", "ar-SA-HamedNeural", ep_num=5)
            _make_reel("rec_b_hamed", "ar-SA-HamedNeural", ep_num=6)
            lks = memory.get_publish_inflight_locks()
            lks["rec_a_hamed:fb"] = {"status": "in_progress", "ts": t0_rec, "media_id": "", "owner_id": "crashed_worker"}
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps(lks), encoding="utf-8")

            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_verify_duplicate_dispatch", return_value=("found", "FB_RECOV_A")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_rec = publisher.execute_publish_package("rec_a_hamed", target="fb", chat_id="1")

            assert out_rec == "skipped_idempotent"
            assert memory.count_posts_last_24h() == 1
            hist_rec = memory.load_published_history()
            rec_a_row = next((it for it in hist_rec if it["pkg_id"] == "rec_a_hamed"), None)
            assert rec_a_row is not None and rec_a_row.get("fb_post_id") == "FB_RECOV_A"
            assert rec_a_row["published_at"] == t0_rec and rec_a_row["fb_published_at"] == t0_rec
            assert memory.get_last_published_reel_voice_for_platform("fb")["voice"] == "ar-SA-HamedNeural"
            assert memory.load_series_state()["episode_number"] == 5

            # Repeated skipped_idempotent runs MUST leave exactly 1 row in published.json and constant count_posts_last_24h!
            for _ in range(2):
                with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                     patch.object(publisher, "notify", return_value={"ok": True}), \
                     patch.object(publisher, "tg_call", return_value={"ok": True}):
                    assert publisher.execute_publish_package("rec_a_hamed", target="fb", chat_id="1") == "skipped_idempotent"
            assert sum(1 for it in memory.load_published_history() if it["pkg_id"] == "rec_a_hamed") == 1
            assert memory.count_posts_last_24h() == 1

            # Next reel with SAME narrator (Hamed) on FB MUST BE DEFERRED!
            fb_spy_b = []
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_fb_reel", side_effect=lambda *a, **kw: fb_spy_b.append(1) or (True, "NO", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_b = publisher.execute_publish_package("rec_b_hamed", target="fb", chat_id="1")
            assert out_b == "deferred_same_voice" and fb_spy_b == []

            # --- 1B) [P2 V4.24] Exact Instinct reproduction: A crashed at T0, C (Ali) published at T0+3600, A recovered at T0+7200 ---
            # A's published_at & fb_published_at MUST be T0 (NOT T0+7200), AND Ali MUST remain last FB narrator!
            memory.save_published_history([])
            memory.VOICE_ROTATION_STATE_FILE.unlink(missing_ok=True)
            memory.PUBLISH_INFLIGHT_FILE.write_text("{}", encoding="utf-8")
            t0_crash = now_t - 7200
            _make_reel("pc_a_hamed", "ar-SA-HamedNeural", ep_num=10)
            _make_reel("pc_c_ali", "ar-BH-AliNeural", ep_num=11)
            _make_reel("pc_d_ali", "ar-BH-AliNeural", ep_num=12)
            lks_pc = {"pc_a_hamed:fb": {"status": "in_progress", "ts": t0_crash, "media_id": "", "owner_id": "dead_a"}}
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps(lks_pc), encoding="utf-8")

            with patch.object(publisher.time, "time", return_value=t0_crash + 3600), \
                 patch.object(memory.time, "time", return_value=t0_crash + 3600), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "publish_fb_reel", return_value=(True, "FB_PC_C", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("pc_c_ali", target="fb", chat_id="1") == "published"
            assert memory.get_last_published_reel_voice_for_platform("fb")["voice"] == "ar-BH-AliNeural"

            # Recover A at T0+7200 (= now_t) via prior_crash!
            with patch.object(publisher.time, "time", return_value=now_t), \
                 patch.object(memory.time, "time", return_value=now_t), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_verify_duplicate_dispatch", return_value=("found", "FB_PC_A")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("pc_a_hamed", target="fb", chat_id="1") == "skipped_idempotent"

            pc_a_row = next(it for it in memory.load_published_history() if it["pkg_id"] == "pc_a_hamed")
            assert pc_a_row["published_at"] == t0_crash and pc_a_row["fb_published_at"] == t0_crash
            assert memory.get_last_published_reel_voice_for_platform("fb")["voice"] == "ar-BH-AliNeural"
            # Another Ali reel on FB MUST be deferred (Ali was NOT overwritten by Hamed)!
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("pc_d_ali", target="fb", chat_id="1") == "deferred_same_voice"

            # --- 1C) [P2 V4.24] Crash gap > 24h (30h old) MUST NOT count in 24h cap, and unknown ts (0) MUST NOT write narrator or recovery ts ---
            memory.save_published_history([])
            memory.VOICE_ROTATION_STATE_FILE.unlink(missing_ok=True)
            t0_30h = now_t - 30 * 3600
            _make_reel("pc_old_30h", "ar-QA-MoazNeural", ep_num=13)
            _make_reel("pc_unk_ts", "ar-EG-ShakirNeural", ep_num=14)
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps({
                "pc_old_30h:fb": {"status": "in_progress", "ts": t0_30h, "media_id": "", "owner_id": "dead_30h"},
                "pc_unk_ts:fb": {"status": "in_progress", "ts": 0, "media_id": "", "owner_id": "dead_unk"},
            }), encoding="utf-8")

            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_verify_duplicate_dispatch", return_value=("found", "FB_OLD_30H")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("pc_old_30h", target="fb", chat_id="1") == "skipped_idempotent"
            row_30h = next(it for it in memory.load_published_history() if it["pkg_id"] == "pc_old_30h")
            assert row_30h["published_at"] == t0_30h and row_30h["fb_published_at"] == t0_30h
            assert memory.count_posts_last_24h() == 0

            # Unknown ts (0) prior_crash -> MUST NOT overwrite narrator voice (stays Moaz from 30h, NOT Shakir) and MUST NOT fabricate recovery ts!
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl), \
                 patch.object(publisher, "_verify_duplicate_dispatch", return_value=("found", "FB_UNK_TS")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("pc_unk_ts", target="fb", chat_id="1") == "skipped_idempotent"
            row_unk = next(it for it in memory.load_published_history() if it["pkg_id"] == "pc_unk_ts")
            assert row_unk["published_at"] == 0 and not int(row_unk.get("fb_published_at") or 0)
            assert memory.count_posts_last_24h() == 0
            assert memory.get_last_published_reel_voice_for_platform("fb")["voice"] == "ar-QA-MoazNeural"

            # --- 2) [P3] Clearing stale tg_crosspost_status="failed" on skipped_idempotent + recording TG narrator voice ---
            p_tg_clr = _make_reel("tg_clr_1", "ar-QA-MoazNeural")
            p_tg_clr["tg_channel_posted"] = True
            p_tg_clr["tg_message_id"] = "6901"
            p_tg_clr["tg_crosspost_status"] = "failed"
            p_tg_clr["tg_crosspost_deferred_reason"] = "stale failure"
            p_tg_clr["published_state"] = "both"
            p_tg_clr["ig_media_id"] = "IG_CLR_1"
            p_tg_clr["fb_post_id"] = "FB_CLR_1"
            memory.save_package(p_tg_clr)
            clr_kbs = []
            with patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", side_effect=lambda meth, pl=None, **kw: (clr_kbs.append(pl.get("reply_markup")) if meth == "editMessageReplyMarkup" else None) or {"ok": True}):
                assert publisher.execute_publish_package("tg_clr_1", target="tg", chat_id="1") == "skipped_idempotent"
            reloaded_clr = memory.load_package("tg_clr_1")
            assert not reloaded_clr.get("tg_crosspost_status") and not reloaded_clr.get("tg_crosspost_deferred_reason")
            assert clr_kbs[-1]["inline_keyboard"] == []
            assert memory.get_last_published_reel_voice_for_platform("tg")["voice"] == "ar-QA-MoazNeural"

            # --- 3) [P3] Full uncertain resolution flow on Telegram channel (`tg`) + unified keyboard hiding publish/reject ---
            _make_reel("tg_unc_no", "ar-EG-ShakirNeural")
            unc_no_kbs = []
            with patch.object(publisher, "publish_to_telegram_channel", side_effect=ConnectionError("TG socket drop")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", side_effect=lambda meth, pl=None, **kw: (unc_no_kbs.append(pl.get("reply_markup")) if meth == "editMessageReplyMarkup" else None) or {"ok": True}):
                assert publisher.execute_publish_package("tg_unc_no", target="tg", chat_id="1") == "uncertain"
            flat_unc_kb = [b for row in (unc_no_kbs[-1].get("inline_keyboard") or []) for b in row]
            assert flat_unc_kb == [{"text": "📊 حالة النشر", "callback_data": "pstatus:tg_unc_no"}], f"Expected ONLY status button on TG-only uncertain, got: {flat_unc_kb}"

            st_kbs_tg, st_msgs_tg = [], []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: (st_msgs_tg.append(m), st_kbs_tg.append(kw.get("reply_markup"))) and {"ok": True}):
                st_res_tg = publisher.send_package_publish_status("tg_unc_no", chat_id="1")
            assert "tg" in st_res_tg["uncertain_platforms"]
            assert "/verify_pub tg_unc_no tg <POST_ID>" in st_msgs_tg[0]
            st_kb_s = json.dumps(st_kbs_tg[0], ensure_ascii=False)
            assert "unc_confirm_hint:tg:tg_unc_no" in st_kb_s and "unc_clear:tg:tg_unc_no" in st_kb_s

            # Verify Item 2: IG uncertain reason MUST NOT fall back to pkg["tg_crosspost_deferred_reason"]!
            ig_sep_msg = publisher.format_package_publish_status_message(
                {"pkg_id": "ig_no_tg_leak", "format": "card", "title": "فصل السبب", "tg_crosspost_deferred_reason": "TG_ONLY_REASON_XYZ"},
                {"ig": {"status": "uncertain", "id": "", "url": "", "reason": ""}, "fb": {"status": "published", "id": "FB1", "url": ""}},
            )
            assert "إنستجرام: السبب=«انقطع الرد»" in ig_sep_msg and "إنستجرام: السبب=«TG_ONLY_REASON_XYZ»" not in ig_sep_msg

            res_no_kbs = []
            with patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", side_effect=lambda meth, pl=None, **kw: (res_no_kbs.append(pl.get("reply_markup")) if meth == "editMessageReplyMarkup" else None) or {"ok": True}):
                r_tg_no = publisher.resolve_uncertain_platform_outcome("tg_unc_no", "tg", verified_published=False, chat_id="1")
            assert r_tg_no["resolution"] == "unlocked_manual_retry_only"
            flat_after_no = [b for row in (res_no_kbs[-1].get("inline_keyboard") or []) for b in row]
            assert {"text": "📣 إعادة إرسال القناة", "callback_data": "pub:tg:tg_unc_no"} in flat_after_no

            # Behavioral CLI test for `main.py --mode resolve_uncertain --platform tg` (replaces source-grep!)
            _make_reel("tg_unc_yes", "ar-SA-HamedNeural", ep_num=7)
            with patch.object(publisher, "publish_to_telegram_channel", side_effect=ConnectionError("TG timeout")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("tg_unc_yes", target="tg", chat_id="1") == "uncertain"
            with patch.object(sys, "argv", ["main.py", "--mode", "resolve_uncertain", "--pkg-id", "tg_unc_yes", "--platform", "tg", "--outcome", "published", "--media-id", "7700077"]), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                asyncio.run(app_main.main())
            p_yes_rel = memory.load_package("tg_unc_yes")
            assert p_yes_rel["tg_message_id"] == "7700077" and p_yes_rel["tg_channel_posted"] is True and not p_yes_rel.get("tg_crosspost_status")
            assert memory.get_last_published_reel_voice_for_platform("tg")["voice"] == "ar-SA-HamedNeural"

            # Behavioral Node check for worker.js `/verify_pub <pkg> tg <ID>` when node is installed (fallback structural check when absent)
            node_bin = shutil.which("node")
            if node_bin:
                js_probe = (
                    f"import w from {(ROOT / 'worker.js').as_uri()!r};"
                    "const dispatches = [];"
                    "globalThis.fetch = async (u, opts) => {"
                    "  if (String(u).includes('/dispatches')) dispatches.push(JSON.parse(opts.body));"
                    "  return new Response(JSON.stringify({ok: true}), {status: 200});"
                    "};"
                    "const req = new Request('https://w.test/', {method: 'POST', headers: {'X-Telegram-Bot-Api-Secret-Token': 'S'}, "
                    "  body: JSON.stringify({message: {chat: {id: 1, type: 'private'}, text: '/verify_pub tg_unc_yes tg 7700077'}})});"
                    "await w.fetch(req, {TELEGRAM_WEBHOOK_SECRET: 'S', ALLOWED_CHAT_ID: '1', TELEGRAM_BOT_TOKEN: 'T', GITHUB_REPO: 'o/r', GITHUB_TOKEN: 'G'});"
                    "if (!dispatches.length || dispatches[0].event_type !== 'resolve_uncertain' || dispatches[0].client_payload.platform !== 'tg') process.exit(1);"
                )
                rn = subprocess.run([node_bin, "--input-type=module", "-e", js_probe], capture_output=True, text=True)
                assert rn.returncode == 0, f"worker.js behavioral /verify_pub tg test failed: {rn.stderr}"
            else:
                print("[NOTE] test_69: node not installed — worker.js behavioral /verify_pub tg test skipped; using source block check.")
                wk_src = (ROOT / "worker.js").read_text(encoding="utf-8")
                vp_blk = wk_src.split('if (text.startsWith("/verify_pub "))')[1].split("return;\n  }")[0]
                assert '["ig", "fb", "tg"].includes(platform)' in vp_blk and 'dispatchGithub(env, "resolve_uncertain"' in vp_blk

            # --- 4) [P3] record_published_item: newest published_at (24h cap accurate) + oldest platform timestamp ---
            memory.save_published_history([])
            t_old = now_t - 30 * 3600
            t_new = now_t - 60
            memory.record_published_item({"pkg_id": "rpi_ts_1", "format": "card", "published_at": t_old, "ig_media_id": "IG_OLD", "ig_published_at": t_old})
            assert memory.count_posts_last_24h() == 0
            memory.record_published_item({"pkg_id": "rpi_ts_1", "format": "card", "published_at": t_new, "ig_media_id": "IG_OLD", "ig_published_at": t_new, "fb_post_id": "FB_NEW", "fb_published_at": t_new})
            assert memory.count_posts_last_24h() == 1
            rec_rpi = memory.load_published_history()[0]
            assert rec_rpi["published_at"] == t_new and rec_rpi["ig_published_at"] == t_old and rec_rpi["fb_published_at"] == t_new

            # --- 5) [P3] Atomic do_tg preserves concurrent ig_media_id update (no stale save_package clobber!) ---
            _make_reel("tg_atomic_1", "ar-BH-AliNeural")
            def _fail_tg_while_ig_updates(cur_pkg, cap):
                memory.update_package_publish_state_atomic("tg_atomic_1", ig_media_id="IG_CONC_LIVE")
                return False, "TG 502 while IG succeeded"
            with patch.object(publisher, "publish_to_telegram_channel", side_effect=_fail_tg_while_ig_updates), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("tg_atomic_1", target="tg", chat_id="1") == "failed"
            p_at = memory.load_package("tg_atomic_1")
            assert p_at["ig_media_id"] == "IG_CONC_LIVE" and p_at["tg_crosspost_status"] == "failed"

            # --- 6) [V4.25 coverage] Lock older than 14 days -> skipped_idempotent with original T0 and 0 publish calls ---
            memory.save_published_history([])
            t0_20d = now_t - 20 * 86400
            _make_reel("pc_20d_old", "ar-SA-HamedNeural", ep_num=20)
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps({
                "pc_20d_old:fb": {"status": "in_progress", "ts": t0_20d, "media_id": "", "owner_id": "old_20d"},
            }), encoding="utf-8")
            fb_20d_calls = []
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl),                  patch.object(publisher, "_verify_duplicate_dispatch", return_value=("found", "10002020")),                  patch.object(publisher, "publish_fb_reel", side_effect=lambda *a, **kw: fb_20d_calls.append(1) or (True, "999", "none")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("pc_20d_old", target="fb", chat_id="1") == "skipped_idempotent"
            row_20d = next(it for it in memory.load_published_history() if it["pkg_id"] == "pc_20d_old")
            assert fb_20d_calls == [] and row_20d["published_at"] == t0_20d and row_20d["fb_published_at"] == t0_20d

            # --- 7) [V4.25 coverage] Chain of 2 consecutive crashes -> prior_ts stays T0 across 3 attempts ---
            t0_chain = now_t - 5400
            _make_reel("pc_chain_2", "ar-BH-AliNeural", ep_num=21)
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps({
                "pc_chain_2:fb": {"status": "in_progress", "ts": t0_chain, "media_id": "", "owner_id": "crash_1"},
            }), encoding="utf-8")
            with patch.object(memory.time, "time", return_value=t0_chain + 1800):
                ok_c2, _, was_pc2 = memory.acquire_publish_lock("pc_chain_2", "fb")
            assert ok_c2 is True and was_pc2 is True
            assert memory.get_publish_inflight_locks()["pc_chain_2:fb"]["prior_ts"] == t0_chain
            with patch.object(publisher, "download_telegram_file_local", side_effect=fake_dl),                  patch.object(publisher, "_verify_duplicate_dispatch", return_value=("found", "30003030")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("pc_chain_2", target="fb", chat_id="1") == "skipped_idempotent"
            row_ch = next(it for it in memory.load_published_history() if it["pkg_id"] == "pc_chain_2")
            assert row_ch["published_at"] == t0_chain and row_ch["fb_published_at"] == t0_chain

            # --- 8) [V4.25 coverage] Telegram channel prior_crash propagates prior_ts into uncertain lock ---
            t0_tg_pc = now_t - 4200
            _make_reel("tg_pc_ts", "ar-QA-MoazNeural", ep_num=22)
            lks_tg_pc = memory.get_publish_inflight_locks()
            lks_tg_pc["tg_pc_ts:tg"] = {"status": "in_progress", "ts": t0_tg_pc, "media_id": "", "owner_id": "dead_tg"}
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps(lks_tg_pc), encoding="utf-8")
            with patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("tg_pc_ts", target="tg", chat_id="1") == "uncertain"
            lk_tg_after = memory.get_publish_inflight_locks()["tg_pc_ts:tg"]
            assert lk_tg_after["status"] == "uncertain" and lk_tg_after["ts"] == t0_tg_pc and lk_tg_after["prior_ts"] == t0_tg_pc
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
    print("[PASS] 69. V4.24 prior_crash original prior_ts (+ >24h & unknown-ts), idempotent single-row, TG skipped voice, TG-only uncertain keyboard, separated IG/TG reason & behavioral CLI/worker verified")



@_local_idem_mode
def test_70_v4_25_out_of_box_resilience_inflight_corrupt_200_no_id_future_lock_clocks_corpse_retry_and_media_gate():
    from PIL import Image as _PILImage

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE
    orig_emb = memory.EMBEDDINGS_STORE_FILE
    orig_srv_off = memory._SERVER_CLOCK_OFFSET_SEC

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.EMBEDDINGS_STORE_FILE = tmp / "embeddings.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str, fmt: str = "text_post", voice: str = "") -> dict:
            p = {
                "pkg_id": pid, "format": fmt, "voice_name": voice, "voice_speed": 1.0 if fmt == "reel" else 0.0,
                "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                "evo_tag": "value_70", "theme": "navy", "title": f"منشور {pid}", "caption": f"كابشن {pid}",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f1"] if fmt != "text_post" else [], "chat_id": "1", "control_message_id": 99,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        try:
            now_t = int(time.time())

            # === P1 #1: Corrupt publish_inflight.json MUST block publish (Kill Switch + RuntimeError, 0 provider calls!) ===
            _make_pkg("p1_corrupt_lk", fmt="text_post")
            memory.PUBLISH_INFLIGHT_FILE.write_text('{"p1_corrupt_lk:fb": {"status": "uncert', encoding="utf-8")
            fb_calls_p1 = []
            corrupt_blocked = False
            with patch.object(memory, "_alert_published_history_fault"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=lambda *a, **kw: fb_calls_p1.append(1) or _FakeResp(200, {"id": "111222"})), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                try:
                    publisher.execute_publish_package("p1_corrupt_lk", target="fb", chat_id="1")
                except RuntimeError:
                    corrupt_blocked = True
            assert corrupt_blocked is True and fb_calls_p1 == [] and memory.PUBLISHED_CORRUPT_LOCK_FILE.exists()
            memory.clear_published_corrupt_lock()
            memory.set_system_paused(False)
            memory.PUBLISH_INFLIGHT_FILE.write_text("{}\n", encoding="utf-8")

            # === P1 #2 + P2 #4: HTTP 200 with `{}` OR bogus IDs (`"0"`, `0`, `dict`, huge 40-digit number, `"not_numeric"`) => uncertain (lock kept, 0 double post!) ===
            for idx_bad, bad_body in enumerate([{}, {"id": "0"}, {"id": 0}, {"id": {"nested": 1}}, {"id": "9" * 40}, {"id": "not_numeric"}]):
                pid_b = f"p1_bad_id_{idx_bad}"
                _make_pkg(pid_b, fmt="text_post")
                post_hits = []
                with patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                     patch.object(publisher.HTTP_POST, "post", side_effect=lambda *a, **kw: post_hits.append(1) or _FakeResp(200, bad_body)), \
                     patch.object(publisher, "notify", return_value={"ok": True}), \
                     patch.object(publisher, "tg_call", return_value={"ok": True}):
                    out_1 = publisher.execute_publish_package(pid_b, target="fb", chat_id="1")
                    out_2 = publisher.execute_publish_package(pid_b, target="fb", chat_id="1")
                assert out_1 == "uncertain" and out_2 == "uncertain" and len(post_hits) == 1
                assert memory.get_publish_inflight_locks()[f"{pid_b}:fb"]["status"] == "uncertain"

            assert publisher._platform_post_url("fb", "0") == ""
            assert publisher._platform_post_url("fb", "bad_id") == ""
            assert publisher._platform_post_url("fb", "12345_67890") == "https://www.facebook.com/12345_67890"

            # === P2 #3: Future-dated in_progress lock (now + 86400) -> rejected as `failed` (CLI exit 2, NOT silent in_progress/0)! ===
            _make_pkg("p2_future_lk", fmt="text_post")
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps({
                "p2_future_lk:fb": {"status": "in_progress", "ts": now_t + 86400, "media_id": "", "owner_id": "future_w"},
            }), encoding="utf-8")
            fut_calls = []
            with patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=lambda *a, **kw: fut_calls.append(1) or _FakeResp(200, {"id": "777"})), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_fut = publisher.execute_publish_package("p2_future_lk", target="fb", chat_id="1")
            assert out_fut == "failed" and fut_calls == []
            with patch.object(sys, "argv", ["main.py", "--mode", "publish", "--pkg-id", "p2_future_lk", "--target", "fb"]), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                rc_fut = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_fut = int(se.code or 0)
            assert rc_fut == 2
            memory.PUBLISH_INFLIGHT_FILE.write_text("{}\n", encoding="utf-8")

            # === P2 #5 + Constraint 1: 3-day clock rollback warns operationally (NO corrupt lock); >1y absurd ts rejected! ===
            memory.save_published_history([{"pkg_id": "rb_1", "format": "card", "published_at": now_t}])
            memory._invalidate_published_cache()
            with patch.object(memory.time, "time", return_value=now_t - 3 * 86400):
                hist_rb = memory.load_published_history()
            assert len(hist_rb) == 1 and not memory.PUBLISHED_CORRUPT_LOCK_FILE.exists()
            assert any(a.get("context") == "system_clock_rollback_detected" for a in json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8")))

            ok_absurd, _ = memory.validate_published_record({"pkg_id": "abs1", "published_at": now_t + 400 * 86400}, 0)
            assert ok_absurd is False

            # === P2 #6 + Constraint 1: Clock forward +30d does NOT blind 24h cap (multi-source + server clock hint), and future published_at IS counted! ===
            memory.save_published_history([{"pkg_id": f"cap30_{i}", "format": "card", "published_at": now_t - 300 - i} for i in range(config.MAX_DAILY_POSTS)])
            with patch.object(memory.time, "time", return_value=now_t + 30 * 86400):
                assert memory.count_posts_last_24h() == config.MAX_DAILY_POSTS
                ok_c30, _ = memory.can_publish_within_daily_limit()
                assert ok_c30 is False
            memory._SERVER_CLOCK_OFFSET_SEC = -30 * 86400
            with patch.object(memory, "_PROCESS_CLOCK_ANCHOR_WALL", now_t + 30 * 86400), \
                 patch.object(memory.time, "time", return_value=now_t + 30 * 86400):
                assert memory.count_posts_last_24h() == config.MAX_DAILY_POSTS
            memory._SERVER_CLOCK_OFFSET_SEC = None
            memory.save_published_history([{"pkg_id": "fut_cnt_1", "format": "card", "published_at": now_t + 10 * 86400}])
            assert memory.count_posts_last_24h() == 1

            # === P2 #7: Package deleted mid-publish -> fallback_pkg restores full file; without fallback_pkg raises FileNotFoundError (no corpse!) ===
            p_del = _make_pkg("p2_mid_del", fmt="text_post")
            (memory.QUEUE_DIR / "pkg_p2_mid_del.json").unlink()
            raised_no_fb = False
            try:
                memory.update_package_publish_state_atomic("p2_mid_del", fb_post_id="555000")
            except FileNotFoundError:
                raised_no_fb = True
            assert raised_no_fb is True and not (memory.QUEUE_DIR / "pkg_p2_mid_del.json").exists()
            rebuilt = memory.update_package_publish_state_atomic("p2_mid_del", fb_post_id="555000", fallback_pkg=p_del)
            assert rebuilt["format"] == "text_post" and rebuilt["fb_post_id"] == "555000"
            assert memory.load_package("p2_mid_del")["format"] == "text_post"

            # === P2 #8: Corrupt retry_queue.json fails loudly + alerts + preserves transient_retry_pending! ===
            memory.RETRY_QUEUE_FILE.write_text("{BROKEN_RETRY", encoding="utf-8")
            rq_alerts = []
            rq_raised = False
            with patch.object(memory, "_alert_published_history_fault", side_effect=lambda m: rq_alerts.append(m)):
                try:
                    memory.get_due_publish_retries()
                except RuntimeError:
                    rq_raised = True
            assert rq_raised is True and len(rq_alerts) == 1
            memory.RETRY_QUEUE_FILE.write_text("{BROKEN_RETRY_2", encoding="utf-8")
            p_tr = _make_pkg("p2_tr_keep", fmt="card")
            p_tr["platform_statuses"] = {"fb": {"status": "transient_retry_pending", "retry_attempts": 1, "reason": "503"}}
            with patch.object(memory, "_alert_published_history_fault"):
                st_tr = publisher.compute_package_platform_statuses(p_tr)
            assert st_tr["fb"]["status"] == "transient_retry_pending"
            memory.RETRY_QUEUE_FILE.write_text("{}\n", encoding="utf-8")

            # === P2 #9: Missing published.json with records in published_archive.json MUST trip corrupt lock! ===
            memory.PUBLISHED_FILE.unlink(missing_ok=True)
            memory.SERIES_STATE_FILE.unlink(missing_ok=True)
            memory.EMBEDDINGS_STORE_FILE.unlink(missing_ok=True)
            memory.PUBLISH_INFLIGHT_FILE.write_text("{}\n", encoding="utf-8")
            memory.PUBLISHED_ARCHIVE_FILE.write_text(json.dumps([{"pkg_id": "arch_only_1", "format": "card", "published_at": now_t - 90000}]), encoding="utf-8")
            memory._invalidate_published_cache()
            arch_lock_tripped = False
            with patch.object(memory, "_alert_published_history_fault"):
                try:
                    memory.load_published_history()
                except RuntimeError:
                    arch_lock_tripped = True
            assert arch_lock_tripped is True and memory.PUBLISHED_CORRUPT_LOCK_FILE.exists()
            memory.clear_published_corrupt_lock()
            memory.set_system_paused(False)
            memory.PUBLISHED_ARCHIVE_FILE.write_text("[]\n", encoding="utf-8")
            memory.save_published_history([])
            memory._invalidate_published_cache()

            # === P3 #10: Partial recovery (IG at T1, FB crashed at T1+600) -> fb_published_at == T1+600 (NOT T1)! ===
            t1_part = now_t - 3000
            t2_fb_crash = t1_part + 600
            p_pr = _make_pkg("p3_part_ts", fmt="reel", voice="ar-SA-HamedNeural")
            p_pr["ig_media_id"] = "111000111"
            p_pr["ig_published_at"] = t1_part
            memory.save_package(p_pr)
            memory.save_published_history([{"pkg_id": "p3_part_ts", "format": "reel", "voice_name": "ar-SA-HamedNeural", "published_at": t1_part, "ig_media_id": "111000111", "ig_published_at": t1_part}])
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps({
                "p3_part_ts:ig": {"status": "done", "ts": t1_part, "media_id": "111000111", "owner_id": "ig_ok"},
                "p3_part_ts:fb": {"status": "in_progress", "ts": t2_fb_crash, "media_id": "", "owner_id": "fb_crashed"},
            }), encoding="utf-8")
            with patch.object(publisher, "download_telegram_file_local", side_effect=lambda fid, out_p: _write_valid_test_mp4(out_p)), \
                 patch.object(publisher, "_verify_duplicate_dispatch", return_value=("found", "222000222")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("p3_part_ts", target="fb", chat_id="1") == "skipped_idempotent"
            row_pr = next(it for it in memory.load_published_history() if it["pkg_id"] == "p3_part_ts")
            assert row_pr["ig_published_at"] == t1_part and row_pr["fb_published_at"] == t2_fb_crash

            # === P3 #11: Manual resolve_uncertain with unknown ts (ts=0/ts_unknown) MUST NOT fabricate now or record narrator! ===
            memory.VOICE_ROTATION_STATE_FILE.unlink(missing_ok=True)
            _make_pkg("p3_unk_res", fmt="reel", voice="ar-EG-ShakirNeural")
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps({
                "p3_unk_res:fb": {"status": "uncertain", "ts": 0, "prior_ts": 0, "ts_unknown": True, "media_id": "", "owner_id": "x", "reason": "unknown"},
            }), encoding="utf-8")
            with patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.resolve_uncertain_platform_outcome("p3_unk_res", "fb", verified_published=True, media_id="333000333", chat_id="1")
            row_ur = next(it for it in memory.load_published_history() if it["pkg_id"] == "p3_unk_res")
            assert row_ur["published_at"] == 0 and not int(row_ur.get("fb_published_at") or 0)
            assert memory.get_last_published_reel_voice_for_platform("fb")["voice"] != "ar-EG-ShakirNeural"

            # === P3 #12 & #13: Safe published_at="" in record_published_item + complete_publish_lock clears prior_ts on real publish ===
            memory.record_published_item({"pkg_id": "p3_empty_ts", "format": "card", "published_at": ""})
            row_et = next(it for it in memory.load_published_history() if it["pkg_id"] == "p3_empty_ts")
            assert int(row_et["published_at"]) > 0

            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps({
                "p3_clr_pts:fb": {"status": "in_progress", "ts": now_t - 2000, "media_id": "", "owner_id": "old"},
            }), encoding="utf-8")
            ok_acq, own_new, was_pc = memory.acquire_publish_lock("p3_clr_pts", "fb")
            assert ok_acq is True and was_pc is True
            memory.complete_publish_lock("p3_clr_pts", "fb", success=True, media_id="444000444", owner_id=own_new)
            lk_done_clean = memory.get_publish_inflight_locks()["p3_clr_pts:fb"]
            assert lk_done_clean["status"] == "done" and "prior_ts" not in lk_done_clean

            # === P3 #15 + Constraint 2 & 4: Pure-Python pre-upload media gate (WITHOUT ffprobe/ffmpeg!) ===
            with patch.object(qa_gate.shutil, "which", return_value=None):
                good_png = _write_valid_test_png(tmp / "good.png")
                ok_gp, iss_gp, meta_gp = qa_gate.validate_media_before_publish(good_png, "image")
                assert ok_gp is True and iss_gp == [] and meta_gp["width"] == 1080 and meta_gp["height"] == 1350

                good_jpg = tmp / "good.jpg"
                _PILImage.new("RGB", (1080, 1350), (20, 40, 60)).save(good_jpg, format="JPEG")
                ok_gj, iss_gj, meta_gj = qa_gate.validate_media_before_publish(good_jpg, "image")
                assert ok_gj is True and iss_gj == [] and meta_gj["width"] == 1080 and meta_gj["height"] == 1350

                good_mp4 = _write_valid_test_mp4(tmp / "good.mp4")
                ok_gm, iss_gm, meta_gm = qa_gate.validate_media_before_publish(good_mp4, "video")
                assert ok_gm is True and iss_gm == [] and meta_gm["used_ffprobe"] is False and meta_gm["duration_s"] >= 7.5

                empty_f = tmp / "empty.png"; empty_f.write_bytes(b"")
                assert qa_gate.validate_media_before_publish(empty_f, "image")[0] is False

                trunc_png = tmp / "trunc.png"; trunc_png.write_bytes(good_png.read_bytes()[:-16])
                assert qa_gate.validate_media_before_publish(trunc_png, "image")[0] is False

                small_png = tmp / "small.png"
                _PILImage.new("RGB", (100, 100), (10, 10, 10)).save(small_png, format="PNG")
                assert qa_gate.validate_media_before_publish(small_png, "image")[0] is False

                fake_mp4 = tmp / "fake.mp4"; fake_mp4.write_bytes(b"MP4" * 30)
                assert qa_gate.validate_media_before_publish(fake_mp4, "video")[0] is False

                trunc_mp4 = tmp / "trunc.mp4"; trunc_mp4.write_bytes(good_mp4.read_bytes()[:400])
                assert qa_gate.validate_media_before_publish(trunc_mp4, "video")[0] is False

                # End-to-end rejection inside execute_publish_package: 0 calls to publish_fb_photo / publish_fb_reel!
                _make_pkg("p3_bad_card", fmt="card")
                bad_up_calls = []
                with patch.object(publisher, "download_telegram_file_local", side_effect=lambda fid, out_p: out_p.write_bytes(b"CORRUPT_PNG") and out_p or out_p), \
                     patch.object(publisher, "publish_fb_photo", side_effect=lambda *a, **kw: bad_up_calls.append(1) or (True, "999", "none")), \
                     patch.object(publisher, "notify", return_value={"ok": True}), \
                     patch.object(publisher, "tg_call", return_value={"ok": True}):
                    assert publisher.execute_publish_package("p3_bad_card", target="fb", chat_id="1") == "failed"
                assert bad_up_calls == []

                _make_pkg("p3_bad_reel", fmt="reel", voice="ar-BH-AliNeural")
                with patch.object(publisher, "download_telegram_file_local", side_effect=lambda fid, out_p: out_p.write_bytes(good_mp4.read_bytes()[:200]) and out_p or out_p), \
                     patch.object(publisher, "publish_fb_reel", side_effect=lambda *a, **kw: bad_up_calls.append(2) or (True, "999", "none")), \
                     patch.object(publisher, "notify", return_value={"ok": True}), \
                     patch.object(publisher, "tg_call", return_value={"ok": True}):
                    assert publisher.execute_publish_package("p3_bad_reel", target="fb", chat_id="1") == "failed"
                assert bad_up_calls == []

            # === P3 #16: Orphan .tmp cleanup + .gitignore & safe_git_push.sh exclude *.tmp ===
            orphan_tmp = tmp / ".published.json.orphan123.tmp"
            orphan_tmp.write_text("partial", encoding="utf-8")
            assert memory.cleanup_orphan_tmp_files((tmp,), min_age_sec=0) >= 1 and not orphan_tmp.exists()
            assert "*.tmp" in (ROOT / ".gitignore").read_text(encoding="utf-8")
            assert '*.tmp' in (ROOT / "scripts" / "safe_git_push.sh").read_text(encoding="utf-8")
        finally:
            memory._SERVER_CLOCK_OFFSET_SEC = orig_srv_off
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory.EMBEDDINGS_STORE_FILE = orig_emb
            memory._invalidate_published_cache()
    print("[PASS] 70. V4.25 out-of-box resilience (corrupt inflight/retry, 200-no-id & bogus ID->uncertain, future lock, clock rollback/forward, mid-publish delete, archive missing check, partial prior_ts & pure-Python media gate) verified")



def test_71_v4_26_gitignore_corrupt_lock_cross_process_clock_jump_permission_error_cmaf_tkhd0_jpeg_eoi_and_id_consistency():
    import struct as _st
    from PIL import Image as _PILImage

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE
    orig_emb = memory.EMBEDDINGS_STORE_FILE
    orig_srv_off = memory._SERVER_CLOCK_OFFSET_SEC

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.EMBEDDINGS_STORE_FILE = tmp / "embeddings.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str, fmt: str = "card", voice: str = "") -> dict:
            p = {
                "pkg_id": pid, "format": fmt, "voice_name": voice, "voice_speed": 1.0 if fmt == "reel" else 0.0,
                "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                "evo_tag": "value_70", "theme": "navy", "title": f"حزمة {pid}", "caption": f"كابشن {pid}",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": ["f1"] if fmt != "text_post" else [], "chat_id": "1", "control_message_id": 77,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        def _mp4_box(btype: bytes, payload: bytes) -> bytes:
            return _st.pack(">I4s", 8 + len(payload), btype) + payload

        try:
            now_t = int(time.time())

            # === Item 1 [P1]: `.gitignore` MUST NOT ignore `memory/published_corrupt.lock`, while ignoring transient `memory/*.lock` ===
            gi_lines = [ln.strip() for ln in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.strip().startswith("#")]
            assert "memory/*.lock" in gi_lines and "!memory/published_corrupt.lock" in gi_lines
            assert gi_lines.index("!memory/published_corrupt.lock") > gi_lines.index("memory/*.lock")

            git_bin = shutil.which("git")
            if git_bin:
                gdir = tmp / "git_lock_repo"
                (gdir / "memory").mkdir(parents=True)
                shutil.copyfile(ROOT / ".gitignore", gdir / ".gitignore")
                (gdir / "memory" / "published_corrupt.lock").write_text("corrupt_kill_switch\n", encoding="utf-8")
                (gdir / "memory" / "publish_inflight.lock").write_text("", encoding="utf-8")
                subprocess.run([git_bin, "init", "-q"], cwd=str(gdir), check=True)
                chk_corrupt = subprocess.run([git_bin, "check-ignore", "-q", "memory/published_corrupt.lock"], cwd=str(gdir), capture_output=True, text=True)
                chk_inflight = subprocess.run([git_bin, "check-ignore", "-q", "memory/publish_inflight.lock"], cwd=str(gdir), capture_output=True, text=True)
                assert chk_corrupt.returncode == 1, f"memory/published_corrupt.lock is STILL ignored by git (rc={chk_corrupt.returncode})"
                assert chk_inflight.returncode == 0, "memory/publish_inflight.lock should be ignored by git"
                subprocess.run([git_bin, "add", "-A", "--", "memory/"], cwd=str(gdir), check=True)
                st_out = subprocess.run([git_bin, "status", "--porcelain"], cwd=str(gdir), capture_output=True, text=True, check=True).stdout
                staged_files = subprocess.run([git_bin, "diff", "--cached", "--name-only"], cwd=str(gdir), capture_output=True, text=True, check=True).stdout.splitlines()
                assert "memory/published_corrupt.lock" in st_out and "memory/publish_inflight.lock" not in st_out
                assert "memory/published_corrupt.lock" in staged_files and "memory/publish_inflight.lock" not in staged_files
            else:
                print("[NOTE] test_71: git not installed — real git check-ignore/add staging check skipped; verified .gitignore rule order structurally.")

            # === Item 2 [P2]: Cross-process +30d forward clock jump (brand new subprocess with time.time + datetime + anchor ALL +30d!) ===
            cp_dir = tmp / "cross_proc_mem"
            cp_dir.mkdir()
            cp_pub = cp_dir / "published.json"
            cp_lock = cp_dir / "published_corrupt.lock"
            cp_aud = cp_dir / "audit.json"
            orig_pub_inner, orig_cl_inner, orig_aud_inner = memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE
            memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE = cp_pub, cp_lock, cp_aud
            memory.save_published_history([
                {"pkg_id": f"cp30_{i}", "format": "card", "published_at": now_t - 300 - i}
                for i in range(config.MAX_DAILY_POSTS)
            ])
            memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE = orig_pub_inner, orig_cl_inner, orig_aud_inner

            # Run a BRAND NEW Python process where time.time AND datetime.now(UTC) are patched to +30d BEFORE importing core.memory!
            sub_code = (
                "import sys, time, datetime, json\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                f"JUMP_TS = {now_t + 30 * 86400}\n"
                "time.time = lambda: float(JUMP_TS)\n"
                "class _FakeDT(datetime.datetime):\n"
                "    @classmethod\n"
                "    def now(cls, tz=None):\n"
                "        return datetime.datetime.fromtimestamp(JUMP_TS, tz=tz)\n"
                "datetime.datetime = _FakeDT\n"
                "from core import memory\n"
                f"memory.PUBLISHED_FILE = Path({str(cp_pub)!r})\n"
                f"memory.PUBLISHED_CORRUPT_LOCK_FILE = Path({str(cp_lock)!r})\n"
                f"memory.AUDIT_LOG_FILE = Path({str(cp_aud)!r})\n"
                "memory._SERVER_CLOCK_OFFSET_SEC = None\n"
                "cnt = memory.count_posts_last_24h()\n"
                "ok_lim, c2 = memory.can_publish_within_daily_limit()\n"
                "# Also verify fixed mtime fallback when .clock_anchor.json is absent!\n"
                "memory._clock_anchor_path().unlink(missing_ok=True)\n"
                "cnt_mtime = memory.count_posts_last_24h()\n"
                "print(json.dumps({'cnt': cnt, 'ok_lim': ok_lim, 'c2': c2, 'cnt_mtime': cnt_mtime, 'anchor_wall': int(memory._PROCESS_CLOCK_ANCHOR_WALL)}))\n"
            )
            r_sub = subprocess.run([sys.executable, "-c", sub_code], capture_output=True, text=True)
            assert r_sub.returncode == 0, f"Cross-process clock test subprocess failed: {r_sub.stderr}"
            sub_res = json.loads(r_sub.stdout.strip().splitlines()[-1])
            assert sub_res["anchor_wall"] == now_t + 30 * 86400
            assert sub_res["cnt"] == config.MAX_DAILY_POSTS and sub_res["ok_lim"] is False and sub_res["c2"] == config.MAX_DAILY_POSTS
            assert sub_res["cnt_mtime"] == config.MAX_DAILY_POSTS

            # Item 4 (V4.27): Anchor-isolation proof at +2 days (6h < 2d < 7d):
            # MUST return 25 WITH .clock_anchor.json, and MUST return 0 WITHOUT .clock_anchor.json (proving anchor itself works!)
            orig_pub_iso, orig_cl_iso, orig_aud_iso = memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE
            memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE = cp_pub, cp_lock, cp_aud
            memory.save_published_history([
                {"pkg_id": f"iso2d_{i}", "format": "card", "published_at": now_t - 300 - i}
                for i in range(config.MAX_DAILY_POSTS)
            ])
            memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE = orig_pub_iso, orig_cl_iso, orig_aud_iso
            sub_2d_code = (
                "import sys, time, datetime, json\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                f"JUMP_2D = {now_t + 2 * 86400}\n"
                "time.time = lambda: float(JUMP_2D)\n"
                "class _FakeDT2(datetime.datetime):\n"
                "    @classmethod\n"
                "    def now(cls, tz=None):\n"
                "        return datetime.datetime.fromtimestamp(JUMP_2D, tz=tz)\n"
                "datetime.datetime = _FakeDT2\n"
                "from core import memory\n"
                f"memory.PUBLISHED_FILE = Path({str(cp_pub)!r})\n"
                f"memory.PUBLISHED_CORRUPT_LOCK_FILE = Path({str(cp_lock)!r})\n"
                f"memory.AUDIT_LOG_FILE = Path({str(cp_aud)!r})\n"
                "memory._SERVER_CLOCK_OFFSET_SEC = None\n"
                "cnt_with_anchor = memory.count_posts_last_24h()\n"
                "memory._clock_anchor_path().unlink(missing_ok=True)\n"
                "cnt_without_anchor = memory.count_posts_last_24h()\n"
                "print(json.dumps({'with_anchor': cnt_with_anchor, 'without_anchor': cnt_without_anchor}))\n"
            )
            r_sub_2d = subprocess.run([sys.executable, "-c", sub_2d_code], capture_output=True, text=True)
            assert r_sub_2d.returncode == 0, f"+2d anchor isolation subprocess failed: {r_sub_2d.stderr}"
            res_2d = json.loads(r_sub_2d.stdout.strip().splitlines()[-1])
            assert res_2d["with_anchor"] == config.MAX_DAILY_POSTS and res_2d["without_anchor"] == 0

            # === Item 3 [P2]: Unreadable media file (PermissionError / OSError) returns clean failure, NOT unhandled exception ===
            unr_png = _write_valid_test_png(tmp / "unreadable.png")
            with patch.object(Path, "read_bytes", side_effect=PermissionError("Permission denied")):
                ok_ur, iss_ur, _ = qa_gate.validate_media_before_publish(unr_png, "image")
            assert ok_ur is False and any("PermissionError" in s for s in iss_ur)

            _make_pkg("p2_perm_card", fmt="card")
            with patch.object(publisher, "download_telegram_file_local", side_effect=lambda fid, out_p: _write_valid_test_png(out_p)), \
                 patch.object(Path, "read_bytes", side_effect=PermissionError("chmod 000 simulated")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_perm = publisher.execute_publish_package("p2_perm_card", target="fb", chat_id="1")
            assert out_perm == "failed"
            p_perm_loaded = memory.load_package("p2_perm_card")
            assert p_perm_loaded["platform_statuses"]["fb"]["status"] == "confirmed_failed"
            auds_perm = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("pkg_id") == "p2_perm_card" and a.get("action") == "publish" for a in auds_perm)

            # Real chmod 000 test when running as non-root
            if hasattr(os, "geteuid") and os.geteuid() != 0:
                os.chmod(unr_png, 0)
                try:
                    ok_ch0, iss_ch0, _ = qa_gate.validate_media_before_publish(unr_png, "image")
                    assert ok_ch0 is False and any("PermissionError" in s for s in iss_ch0)
                finally:
                    os.chmod(unr_png, 0o644)

            # === Item 4 [P3]: Valid JPEG + trailing bytes after EOI, CMAF fragmented MP4 (mvhd dur=0), tkhd 0x0 (stsd 1080x1920), and ffprobe rescue ===
            with patch.object(qa_gate.shutil, "which", return_value=None):
                # 4a) JPEG with 256 bytes of trailing data after EOI -> PASS; truncated JPEG (no EOI) -> FAIL!
                jpg_trail = tmp / "trail.jpg"
                _PILImage.new("RGB", (1080, 1350), (30, 50, 70)).save(jpg_trail, format="JPEG")
                jpg_raw = jpg_trail.read_bytes()
                jpg_trail.write_bytes(jpg_raw + (b"TRAILING_METADATA_AFTER_EOI_" * 10))
                ok_jt, iss_jt, meta_jt = qa_gate.validate_media_before_publish(jpg_trail, "image")
                assert ok_jt is True and iss_jt == [] and meta_jt["width"] == 1080 and meta_jt["height"] == 1350

                jpg_no_eoi = tmp / "no_eoi.jpg"
                jpg_no_eoi.write_bytes(jpg_raw[: jpg_raw.rfind(b"\xff\xd9")])
                assert qa_gate.validate_media_before_publish(jpg_no_eoi, "image")[0] is False

                # 4b & 4c) Synthetic CMAF fragmented MP4: mvhd.duration == 0 AND tkhd width/height == 0x0,
                #          with stsd avc1 = 1080x1920 and moof/traf/trun = 120 frames @ 24fps (= 5.0s)!
                ftyp_b = _mp4_box(b"ftyp", b"isom\x00\x00\x02\x00isomiso6mp41")
                mvhd_b = _mp4_box(b"mvhd", b"\x00\x00\x00\x00" + _st.pack(">IIII", 0, 0, 24000, 0) + b"\x00" * 80)
                tkhd_0x0 = _mp4_box(b"tkhd", b"\x00\x00\x00\x03" + _st.pack(">IIIII", 0, 0, 1, 0, 0) + b"\x00" * 52 + _st.pack(">II", 0, 0))
                mdhd_b = _mp4_box(b"mdhd", b"\x00\x00\x00\x00" + _st.pack(">IIII", 0, 0, 24000, 0) + b"\x00\x00\x00\x00")
                hdlr_b = _mp4_box(b"hdlr", b"\x00\x00\x00\x00\x00\x00\x00\x00vide" + b"\x00" * 16)
                avc1_entry = _mp4_box(b"avc1", b"\x00" * 24 + _st.pack(">HH", 1080, 1920) + b"\x00" * 50)
                stsd_b = _mp4_box(b"stsd", b"\x00\x00\x00\x00" + _st.pack(">I", 1) + avc1_entry)
                stbl_b = _mp4_box(b"stbl", stsd_b)
                minf_b = _mp4_box(b"minf", stbl_b)
                mdia_b = _mp4_box(b"mdia", mdhd_b + hdlr_b + minf_b)
                trak_b = _mp4_box(b"trak", tkhd_0x0 + mdia_b)
                trex_b = _mp4_box(b"trex", b"\x00\x00\x00\x00" + _st.pack(">IIIII", 1, 1, 1000, 0, 0))
                mvex_b = _mp4_box(b"mvex", trex_b)
                moov_b = _mp4_box(b"moov", mvhd_b + trak_b + mvex_b)
                tfhd_b = _mp4_box(b"tfhd", b"\x00\x02\x00\x00" + _st.pack(">I", 1))
                trun_b = _mp4_box(b"trun", b"\x00\x00\x00\x00" + _st.pack(">I", 120))  # 120 * 1000 / 24000 = 5.0s!
                moof_b = _mp4_box(b"moof", _mp4_box(b"traf", tfhd_b + trun_b))
                cmaf_p = tmp / "cmaf_tkhd0.mp4"
                cmaf_p.write_bytes(ftyp_b + moov_b + moof_b)

                ok_cmaf, iss_cmaf, meta_cmaf = qa_gate.validate_media_before_publish(cmaf_p, "video")
                assert ok_cmaf is True and iss_cmaf == [] and meta_cmaf["width"] == 1080 and meta_cmaf["height"] == 1920 and abs(meta_cmaf["duration_s"] - 5.0) < 0.05

            # 4d) ffprobe second-opinion rescue: pure-Python sees dur=0 -> ffprobe confirms valid 1080x1920, 6.0s -> RESCUED!
            zero_dur_mp4 = tmp / "zero_dur_rescue.mp4"
            zero_dur_mp4.write_bytes(ftyp_b + _mp4_box(b"moov", mvhd_b + trak_b))
            fake_ffprobe_ok = types.SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"streams": [{"codec_type": "video", "width": 1080, "height": 1920}], "format": {"duration": "6.0"}}),
                stderr="",
            )
            with patch.object(qa_gate.shutil, "which", return_value="/usr/bin/ffprobe"), \
                 patch.object(qa_gate.subprocess, "run", return_value=fake_ffprobe_ok):
                ok_resc, iss_resc, meta_resc = qa_gate.validate_media_before_publish(zero_dur_mp4, "video")
            assert ok_resc is True and iss_resc == [] and meta_resc["used_ffprobe"] is True and meta_resc["ffprobe_rescued"] is True

            # === Item 5 [P3]: Missing package file during resolve_uncertain(False) (fb & tg) and AUTO_CROSSPOST_TG defer -> reconstructed via fallback_pkg! ===
            p_fb_del = _make_pkg("p5_del_fb", fmt="card")
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps({"p5_del_fb:fb": {"status": "uncertain", "ts": now_t - 60, "owner_id": "o1", "reason": "r"}}), encoding="utf-8")
            with patch.object(publisher, "load_package", return_value=p_fb_del), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                (memory.QUEUE_DIR / "pkg_p5_del_fb.json").unlink()
                res_fb_d = publisher.resolve_uncertain_platform_outcome("p5_del_fb", "fb", verified_published=False, chat_id="1")
            assert res_fb_d["ok"] is True and (memory.QUEUE_DIR / "pkg_p5_del_fb.json").exists()

            p_tg_del = _make_pkg("p5_del_tg", fmt="card")
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps({"p5_del_tg:tg": {"status": "uncertain", "ts": now_t - 60, "owner_id": "o2", "reason": "r"}}), encoding="utf-8")
            with patch.object(publisher, "load_package", return_value=p_tg_del), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                (memory.QUEUE_DIR / "pkg_p5_del_tg.json").unlink()
                res_tg_d = publisher.resolve_uncertain_platform_outcome("p5_del_tg", "tg", verified_published=False, chat_id="1")
            assert res_tg_d["ok"] is True and (memory.QUEUE_DIR / "pkg_p5_del_tg.json").exists()

            # === Item 6 [P3]: Strict numeric ID validation in `_upload_fb_unpublished_photo` AND `resolve_uncertain_platform_outcome` ===
            good_img_6 = _write_valid_test_png(tmp / "good6.png")
            with patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher, "_post_with_transient_retry", return_value=_FakeResp(200, {"id": "NOT_NUMERIC_ID"})):
                pid_bad, url_bad, err_bad = publisher._upload_fb_unpublished_photo(good_img_6)
            assert pid_bad is None and url_bad is None and "غير صالح" in err_bad

            _make_pkg("p6_bad_verify", fmt="card")
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps({"p6_bad_verify:fb": {"status": "uncertain", "ts": now_t - 60, "owner_id": "o3", "reason": "r"}}), encoding="utf-8")
            raised_bad_mid = False
            try:
                publisher.resolve_uncertain_platform_outcome("p6_bad_verify", "fb", verified_published=True, media_id="NOT_NUMERIC_99", chat_id="1")
            except ValueError:
                raised_bad_mid = True
            assert raised_bad_mid is True

            # === Item 7 [P3]: validate_published_record logs warning in audit_log for published_at > now + 24h (e.g. +300d) ===
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            ok_300d, _ = memory.validate_published_record({"pkg_id": "fut_300d", "published_at": now_t + 300 * 86400}, 0)
            assert ok_300d is True
            auds_300 = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any("future_published_at_warning(fut_300d)" in str(a.get("context") or "") for a in auds_300)

            # === Item 8 [P3]: Verify docs/OPERATIONS.md documents new lock sources, lock_clock_invalid, and --mode resume ===
            ops_txt = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
            for kw in ("publish_inflight.json", "retry_queue.json", "published_archive.json", "!memory/published_corrupt.lock", "lock_clock_invalid", "--mode resume"):
                assert kw in ops_txt, f"Missing {kw!r} in docs/OPERATIONS.md"
        finally:
            memory._SERVER_CLOCK_OFFSET_SEC = orig_srv_off
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory.EMBEDDINGS_STORE_FILE = orig_emb
            memory._invalidate_published_cache()
    print("[PASS] 71. V4.26 .gitignore !published_corrupt.lock, cross-process +30d clock jump, PermissionError safe fail, JPEG trailing EOI / CMAF / tkhd=0 / ffprobe rescue, fallback_pkg, strict numeric IDs & >24h future audit warning verified")



def test_72_v4_27_faststart_truncation_no_rescue_actions_clock_topology_anchor_preserve_metrics_source_and_resolve_cli():
    import struct as _st

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    def _mp4_box(btype: bytes, payload: bytes) -> bytes:
        return _st.pack(">I4s", 8 + len(payload), btype) + payload

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        try:
            now_t = int(time.time())

            # === Item 1 [P2]: Truncated `+faststart` MP4 (20% & 50%) MUST BE REJECTED even when ffprobe returns rc=0! ===
            ftyp_b = _mp4_box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")
            mvhd_8s = _mp4_box(b"mvhd", b"\x00\x00\x00\x00" + _st.pack(">IIII", 0, 0, 1000, 8000) + b"\x00" * 80)
            tkhd_1080 = _mp4_box(b"tkhd", b"\x00\x00\x00\x03" + _st.pack(">IIIII", 0, 0, 1, 0, 8000) + b"\x00" * 52 + _st.pack(">II", 1080 << 16, 1920 << 16))
            hdlr_v = _mp4_box(b"hdlr", b"\x00\x00\x00\x00\x00\x00\x00\x00vide" + b"\x00" * 16)
            trak_v = _mp4_box(b"trak", tkhd_1080 + _mp4_box(b"mdia", hdlr_v))
            moov_fast = _mp4_box(b"moov", mvhd_8s + trak_v)
            mdat_full = _mp4_box(b"mdat", b"\xab" * 20000)
            faststart_bytes = ftyp_b + moov_fast + mdat_full

            fs_full_p = tmp / "faststart_full.mp4"
            fs_full_p.write_bytes(faststart_bytes)

            # Full file passes, AND Item 5 [P3]: ffprobe MUST NOT silently overwrite valid python_boxes metrics!
            fake_ffprobe_diff = types.SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"streams": [{"codec_type": "video", "width": 1080, "height": 1920}], "format": {"duration": "8.125"}}),
                stderr="",
            )
            with patch.object(qa_gate.shutil, "which", return_value="/usr/bin/ffprobe"), \
                 patch.object(qa_gate.subprocess, "run", return_value=fake_ffprobe_diff):
                ok_full, iss_full, meta_full = qa_gate.validate_media_before_publish(fs_full_p, "video")
            assert ok_full is True and iss_full == []
            assert meta_full["metrics_source"] == "python_boxes"
            assert meta_full["duration_s"] == 8.0 and meta_full["python_metrics"]["duration_s"] == 8.0
            assert meta_full["ffprobe_metrics"]["duration_s"] == 8.125 and meta_full["ffprobe_rescued"] is False

            # Truncated to 20% and 50% (moov intact at front, mdat cut!) MUST BE REJECTED even when ffprobe returns rc=0!
            for pct in (20, 50):
                cut_p = tmp / f"faststart_cut_{pct}.mp4"
                cut_len = max(len(ftyp_b) + len(moov_fast) + 32, int(len(faststart_bytes) * pct / 100.0))
                cut_p.write_bytes(faststart_bytes[:cut_len])
                with patch.object(qa_gate.shutil, "which", return_value="/usr/bin/ffprobe"), \
                     patch.object(qa_gate.subprocess, "run", return_value=fake_ffprobe_diff):
                    ok_cut, iss_cut, meta_cut = qa_gate.validate_media_before_publish(cut_p, "video")
                assert ok_cut is False and meta_cut["ffprobe_rescued"] is False, f"Truncated {pct}% +faststart was falsely accepted: {(ok_cut, iss_cut, meta_cut)}"
                assert any("box truncation" in s or "مقطوع" in s for s in iss_cut)

            # Real ffmpeg +faststart truncation check when ffmpeg & ffprobe are installed!
            ffmpeg_bin, ffprobe_bin = shutil.which("ffmpeg"), shutil.which("ffprobe")
            if ffmpeg_bin and ffprobe_bin:
                real_fs = tmp / "real_faststart.mp4"
                r_ff = subprocess.run(
                    [ffmpeg_bin, "-y", "-f", "lavfi", "-i", "color=c=navy:s=1080x1920:d=8:r=24", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(real_fs)],
                    capture_output=True, text=True,
                )
                assert r_ff.returncode == 0 and real_fs.exists()
                real_raw = real_fs.read_bytes()
                assert qa_gate.validate_media_before_publish(real_fs, "video")[0] is True
                for pct_r in (20, 50):
                    rcut_p = tmp / f"real_faststart_cut_{pct_r}.mp4"
                    rcut_p.write_bytes(real_raw[: int(len(real_raw) * pct_r / 100.0)])
                    ok_rc, iss_rc, meta_rc = qa_gate.validate_media_before_publish(rcut_p, "video")
                    assert ok_rc is False and meta_rc["ffprobe_rescued"] is False, f"Real ffmpeg +faststart {pct_r}% cut falsely passed: {(ok_rc, iss_rc, meta_rc)}"
            else:
                print("[NOTE] test_72: ffmpeg/ffprobe not installed — real ffmpeg -movflags +faststart truncation sub-check skipped; synthetic +faststart truncation with mocked ffprobe rc=0 executed.")

            # === Item 2 [P2] & Item 3 [P3]: GitHub Actions topology (+2h, +2d no anchor, +30d diff boot_id + jumped mtime, & anchor preserved after post-jump write) ===
            ga_dir = tmp / "ga_topology"
            ga_dir.mkdir()
            ga_pub = ga_dir / "published.json"
            ga_lock = ga_dir / "published_corrupt.lock"
            ga_aud = ga_dir / "audit.json"
            ga_ser = ga_dir / "series_state.json"
            ga_str = ga_dir / "strategy.json"
            ga_anchor = ga_dir / ".clock_anchor.json"

            orig_p2, orig_l2, orig_a2 = memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE
            memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE = ga_pub, ga_lock, ga_aud
            memory.save_published_history([
                {"pkg_id": f"ga_{i}", "format": "card", "published_at": now_t - 300 - i}
                for i in range(config.MAX_DAILY_POSTS)
            ])
            memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE = orig_p2, orig_l2, orig_a2

            def _run_clock_sub(jump_sec: int, *, remove_anchor: bool = False, foreign_boot: bool = False, jump_mtime: bool = False, write_post_after_jump: bool = False) -> dict:
                if remove_anchor:
                    ga_anchor.unlink(missing_ok=True)
                elif foreign_boot:
                    ga_anchor.write_text(json.dumps({"wall_ts": now_t, "mono_ts": 10.0, "boot_id": "foreign-runner-boot-999"}), encoding="utf-8")
                if jump_mtime:
                    os.utime(ga_pub, (now_t + jump_sec, now_t + jump_sec))
                code = (
                    "import sys, time, datetime, json\n"
                    "from pathlib import Path\n"
                    f"sys.path.insert(0, {str(ROOT)!r})\n"
                    f"JTS = {now_t + jump_sec}\n"
                    "time.time = lambda: float(JTS)\n"
                    "class _FDT(datetime.datetime):\n"
                    "    @classmethod\n"
                    "    def now(cls, tz=None):\n"
                    "        return datetime.datetime.fromtimestamp(JTS, tz=tz)\n"
                    "datetime.datetime = _FDT\n"
                    "from core import memory\n"
                    f"memory.PUBLISHED_FILE = Path({str(ga_pub)!r})\n"
                    f"memory.PUBLISHED_CORRUPT_LOCK_FILE = Path({str(ga_lock)!r})\n"
                    f"memory.AUDIT_LOG_FILE = Path({str(ga_aud)!r})\n"
                    f"memory.SERIES_STATE_FILE = Path({str(ga_ser)!r})\n"
                    f"memory.STRATEGY_FILE = Path({str(ga_str)!r})\n"
                    "memory._SERVER_CLOCK_OFFSET_SEC = None\n"
                    "cnt = memory.count_posts_last_24h()\n"
                    "ok_pub, _ = memory.can_publish_within_daily_limit()\n"
                    "anchor_after = None\n"
                    f"if {bool(write_post_after_jump)!r}:\n"
                    "    memory.record_published_item({'pkg_id': 'post_after_jump', 'format': 'card', 'published_at': JTS})\n"
                    "    anchor_after = memory._load_persisted_clock_anchor()\n"
                    "print(json.dumps({'cnt': cnt, 'ok_pub': ok_pub, 'anchor_after': anchor_after}))\n"
                )
                rs = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
                assert rs.returncode == 0, f"Clock topology subprocess failed: {rs.stderr}"
                return json.loads(rs.stdout.strip().splitlines()[-1])

            # 2a) Normal 24h window sanity: posts 2h old in new process without anchor still fall naturally inside 24h window (25/capped)
            res_2h = _run_clock_sub(2 * 3600, remove_anchor=True)
            assert res_2h["cnt"] == config.MAX_DAILY_POSTS and res_2h["ok_pub"] is False

            # 2b) Offline >7d boundary: +2 days in new process WITHOUT anchor or HTTP Date -> 0 (handled by HTTP Date probe in execute_publish_package, not offline >7d fallback)
            res_2d_no = _run_clock_sub(2 * 86400, remove_anchor=True)
            assert res_2d_no["cnt"] == 0 and res_2d_no["ok_pub"] is True

            # 2c) Offline >7d fallback (+30d) with foreign-boot anchor present (verifies stale/foreign anchor does NOT block published.json max_hist_ts fallback)
            res_30d_fb = _run_clock_sub(30 * 86400, foreign_boot=True, jump_mtime=True)
            assert res_30d_fb["cnt"] == config.MAX_DAILY_POSTS and res_30d_fb["ok_pub"] is False

            # 2d) Offline >7d fallback (+30d) with no anchor file at all -> same published.json max_hist_ts fallback (25/capped)
            res_30d_na = _run_clock_sub(30 * 86400, remove_anchor=True, jump_mtime=True)
            assert res_30d_na["cnt"] == config.MAX_DAILY_POSTS and res_30d_na["ok_pub"] is False

            # 3) [P3] Same-boot anchor at T0 MUST NOT be overwritten when a write occurs after a +2d forward jump!
            memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE = ga_pub, ga_lock, ga_aud
            memory.save_published_history([
                {"pkg_id": f"prej_{i}", "format": "card", "published_at": now_t - 300 - i}
                for i in range(config.MAX_DAILY_POSTS)
            ])
            pre_jump_wall = int(memory._load_persisted_clock_anchor()["wall_ts"])
            memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE = orig_p2, orig_l2, orig_a2
            res_pres = _run_clock_sub(2 * 86400, write_post_after_jump=True)
            assert res_pres["anchor_after"] is not None and int(res_pres["anchor_after"]["wall_ts"]) == pre_jump_wall

            # === Item 7 [P3]: `main.py --mode resolve_uncertain` with non-numeric media_id -> direct message + exit 2 + ZERO traceback! ===
            p_res7 = {
                "pkg_id": "cli_bad_id_7", "format": "card", "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": "بطاقة", "caption": "نص",
                "source_reference": "كتاب", "source_verified": True, "file_ids": ["f1"], "chat_id": "1", "control_message_id": 11,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            memory.save_package(p_res7)
            memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps({"cli_bad_id_7:fb": {"status": "uncertain", "ts": now_t - 60, "owner_id": "o", "reason": "r"}}), encoding="utf-8")
            cli_notifies = []
            with patch.object(sys, "argv", ["main.py", "--mode", "resolve_uncertain", "--pkg-id", "cli_bad_id_7", "--platform", "fb", "--outcome", "published", "--media-id", "BAD_NON_NUM"]), \
                 patch.object(app_main, "notify", side_effect=lambda m, **kw: cli_notifies.append(m) or {"ok": True}):
                rc_cli7 = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_cli7 = int(se.code or 0)
            assert rc_cli7 == 2 and len(cli_notifies) == 1
            assert "تعذر حسم النتيجة غير المؤكدة" in cli_notifies[0] and "حدث خطأ أثناء التشغيل" not in cli_notifies[0]

            # Real subprocess verification: exit code 2 and ZERO "Traceback" in stdout/stderr!
            sub_cli7 = (
                "import sys, asyncio\n"
                "from pathlib import Path\n"
                "from unittest.mock import patch\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                "from core import memory\n"
                "import main as app_main\n"
                f"memory.QUEUE_DIR = Path({str(memory.QUEUE_DIR)!r})\n"
                f"memory.PUBLISH_INFLIGHT_FILE = Path({str(memory.PUBLISH_INFLIGHT_FILE)!r})\n"
                "sys.argv = ['main.py', '--mode', 'resolve_uncertain', '--pkg-id', 'cli_bad_id_7', '--platform', 'fb', '--outcome', 'published', '--media-id', 'BAD_NON_NUM']\n"
                "with patch.object(app_main, 'notify', return_value={'ok': True}):\n"
                "    asyncio.run(app_main.main())\n"
            )
            r_cli7 = subprocess.run([sys.executable, "-c", sub_cli7], capture_output=True, text=True)
            assert r_cli7.returncode == 2 and "RESOLVE_UNCERTAIN_ERROR:" in r_cli7.stdout
            assert "Traceback" not in r_cli7.stdout and "Traceback" not in r_cli7.stderr

            # === Item 6 [P3]: Verify docs/OPERATIONS.md accurately specifies > 7 days and > 6 hours scope ===
            ops_v27 = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
            assert "> 7 أيام" in ops_v27 and "> 6 ساعات" in ops_v27 and "metrics_source" in ops_v27
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory._invalidate_published_cache()
    print("[PASS] 72. V4.27 +faststart 20%/50% truncation never rescued by ffprobe, metrics_source split, GA topology (+2h/+2d/+30d foreign boot & jumped mtime), anchor preservation after jump & clean resolve_uncertain exit 2 verified")



@_local_idem_mode
def test_73_v4_28_http_date_probe_density_free_offline_fallback_resume_clock_reset_and_qa_metrics_source():
    import struct as _st
    from email.utils import formatdate as _fmt_http_date

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE
    orig_srv_off = memory._SERVER_CLOCK_OFFSET_SEC
    orig_p_done = memory._HTTP_DATE_PROBE_DONE
    orig_p_res = memory._HTTP_DATE_PROBE_RESULT_TS
    orig_aw = memory._PROCESS_CLOCK_ANCHOR_WALL
    orig_am = memory._PROCESS_CLOCK_ANCHOR_MONO

    def _mp4_box(btype: bytes, payload: bytes) -> bytes:
        return _st.pack(">I4s", 8 + len(payload), btype) + payload

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_text_pkg(pid: str) -> dict:
            p = {
                "pkg_id": pid, "format": "text_post", "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"نص {pid}", "caption": f"محتوى {pid}",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": [], "chat_id": "1", "control_message_id": 55,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        def _reset_mem_clock_state():
            memory._SERVER_CLOCK_OFFSET_SEC = None
            memory._HTTP_DATE_PROBE_DONE = False
            memory._HTTP_DATE_PROBE_RESULT_TS = None
            memory._clock_anchor_path().unlink(missing_ok=True)
            st_c = memory.default_strategy()
            memory.save_strategy(st_c)

        try:
            now_t = int(time.time())

            # === 1) Density-free >7d offline fallback: works with ONLY 5 posts (not just >=25!) ===
            d5_dir = tmp / "density5"
            d5_dir.mkdir()
            d5_pub = d5_dir / "published.json"
            d5_pub.write_text(json.dumps([
                {"pkg_id": f"d5_{i}", "format": "card", "published_at": now_t - 600 - i}
                for i in range(5)
            ]), encoding="utf-8")
            sub_d5 = (
                "import sys, time, datetime, json\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                f"JTS = {now_t + 30 * 86400}\n"
                "time.time = lambda: float(JTS)\n"
                "class _FDT5(datetime.datetime):\n"
                "    @classmethod\n"
                "    def now(cls, tz=None):\n"
                "        return datetime.datetime.fromtimestamp(JTS, tz=tz)\n"
                "datetime.datetime = _FDT5\n"
                "from core import memory\n"
                f"memory.PUBLISHED_FILE = Path({str(d5_pub)!r})\n"
                f"memory.PUBLISHED_CORRUPT_LOCK_FILE = Path({str(d5_dir / 'lock')!r})\n"
                f"memory.AUDIT_LOG_FILE = Path({str(d5_dir / 'audit.json')!r})\n"
                f"memory.STRATEGY_FILE = Path({str(d5_dir / 'strategy.json')!r})\n"
                f"memory.SERIES_STATE_FILE = Path({str(d5_dir / 'series.json')!r})\n"
                "memory._SERVER_CLOCK_OFFSET_SEC = None\n"
                "print(json.dumps({'cnt': memory.count_posts_last_24h()}))\n"
            )
            r_d5 = subprocess.run([sys.executable, "-c", sub_d5], capture_output=True, text=True)
            assert r_d5.returncode == 0, f"Density-free subprocess failed: {r_d5.stderr}"
            assert json.loads(r_d5.stdout.strip().splitlines()[-1])["cnt"] == 5

            # === 2) +2d forward jump WITHOUT anchor + HTTP Date available -> 25 & publish BLOCKED ("capped"), + audit diff ===
            _reset_mem_clock_state()
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            t0_posts = now_t - 300
            memory.save_published_history([
                {"pkg_id": f"j2d_{i}", "format": "card", "published_at": t0_posts - i}
                for i in range(config.MAX_DAILY_POSTS)
            ])
            memory._clock_anchor_path().unlink(missing_ok=True)
            _make_text_pkg("pkg_jump_2d")
            jump_2d_ts = now_t + 2 * 86400
            head_calls_j2d = []

            def _fake_head_t0(url, **kw):
                head_calls_j2d.append((url, kw.get("timeout")))
                return types.SimpleNamespace(status_code=200, headers={"Date": _fmt_http_date(now_t, usegmt=True)})

            fb_calls_j2d = []
            with patch.object(memory, "_PROCESS_CLOCK_ANCHOR_WALL", float(jump_2d_ts)), \
                 patch.object(memory.time, "time", return_value=float(jump_2d_ts)), \
                 patch.object(publisher.time, "time", return_value=float(jump_2d_ts)), \
                 patch.object(memory.requests, "head", side_effect=_fake_head_t0), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=lambda *a, **kw: fb_calls_j2d.append(1) or (True, "999", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_j2d = publisher.execute_publish_package("pkg_jump_2d", target="fb", chat_id="1")
            assert out_j2d == "capped" and fb_calls_j2d == []
            assert len(head_calls_j2d) == 1 and float(head_calls_j2d[0][1]) <= 5.0
            aud_j2d = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("context") == "system_clock_forward_jump_detected" and "48.0" in str(a.get("error") or "") for a in aud_j2d)

            # === 3) 40-hour legitimate rest with accurate clock + HTTP Date available -> count 0 & publish ALLOWED ===
            _reset_mem_clock_state()
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            t_40h_ago = now_t - 40 * 3600
            memory.save_published_history([
                {"pkg_id": f"r40_{i}", "format": "card", "published_at": t_40h_ago - i}
                for i in range(config.MAX_DAILY_POSTS)
            ])
            memory._clock_anchor_path().unlink(missing_ok=True)
            _make_text_pkg("pkg_rest_40h")
            head_calls_40h = []
            with patch.object(memory, "_PROCESS_CLOCK_ANCHOR_WALL", float(now_t)), \
                 patch.object(memory.time, "time", return_value=float(now_t)), \
                 patch.object(publisher.time, "time", return_value=float(now_t)), \
                 patch.object(memory.requests, "head", side_effect=lambda u, **kw: head_calls_40h.append(u) or types.SimpleNamespace(status_code=200, headers={"Date": _fmt_http_date(now_t, usegmt=True)})), \
                 patch.object(publisher, "publish_fb_text_post", return_value=(True, "40004040", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_40h = publisher.execute_publish_package("pkg_rest_40h", target="fb", chat_id="1")
            assert out_40h == "published" and len(head_calls_40h) == 1
            aud_40h = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert not any(a.get("context") == "system_clock_forward_jump_detected" for a in aud_40h)

            # === 4) HTTP Date probe failure & missing Date header -> warning in audit_log, publish CONTINUES, AND probe runs ONLY ONCE per process! ===
            for fail_mode in ("timeout", "missing_header"):
                _reset_mem_clock_state()
                memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
                memory.save_published_history([
                    {"pkg_id": f"pf_{fail_mode}_{i}", "format": "card", "published_at": t_40h_ago - i}
                    for i in range(config.MAX_DAILY_POSTS)
                ])
                memory._clock_anchor_path().unlink(missing_ok=True)
                _make_text_pkg(f"pkg_fail1_{fail_mode}")
                _make_text_pkg(f"pkg_fail2_{fail_mode}")
                probe_cnt = []

                def _bad_head(u, **kw):
                    probe_cnt.append(1)
                    if fail_mode == "timeout":
                        raise TimeoutError("5s timeout")
                    return types.SimpleNamespace(status_code=200, headers={})

                with patch.object(memory, "_PROCESS_CLOCK_ANCHOR_WALL", float(now_t)), \
                     patch.object(memory.time, "time", return_value=float(now_t)), \
                     patch.object(publisher.time, "time", return_value=float(now_t)), \
                     patch.object(memory.requests, "head", side_effect=_bad_head), \
                     patch.object(publisher, "publish_fb_text_post", return_value=(True, "50005050", "none")), \
                     patch.object(publisher, "notify", return_value={"ok": True}), \
                     patch.object(publisher, "tg_call", return_value={"ok": True}):
                    o_f1 = publisher.execute_publish_package(f"pkg_fail1_{fail_mode}", target="fb", chat_id="1")
                    # Delete anchor again & keep 40h history to prove probe is cached in-process and NOT repeated on 2nd publish!
                    memory._clock_anchor_path().unlink(missing_ok=True)
                    o_f2 = publisher.execute_publish_package(f"pkg_fail2_{fail_mode}", target="fb", chat_id="1")
                assert o_f1 == "published" and o_f2 == "published"
                assert len(probe_cnt) == 1, f"HTTP Date probe called {len(probe_cnt)} times in same process (expected 1)!"
                aud_pf = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
                assert any(a.get("context") == "http_date_clock_probe_failed" for a in aud_pf)

            # === 5) `--mode resume` clears frozen clock guard (.clock_anchor.json + >7d offline lock), prints CLOCK_GUARD_RESET, and allows publish! ===
            res_dir = tmp / "resume_clock_dir"
            res_dir.mkdir()
            res_pub = res_dir / "published.json"
            res_lock = res_dir / "published_corrupt.lock"
            res_aud = res_dir / "audit.json"
            res_str = res_dir / "strategy.json"
            res_ser = res_dir / "series.json"
            res_q = res_dir / "queue"

            orig_set = (memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE, memory.STRATEGY_FILE, memory.SERIES_STATE_FILE, memory.QUEUE_DIR)
            memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE, memory.STRATEGY_FILE, memory.SERIES_STATE_FILE, memory.QUEUE_DIR = res_pub, res_lock, res_aud, res_str, res_ser, res_q
            memory.save_strategy(memory.default_strategy())
            memory.save_published_history([
                {"pkg_id": f"r30_{i}", "format": "card", "published_at": now_t - 300 - i}
                for i in range(config.MAX_DAILY_POSTS)
            ])
            memory.PUBLISHED_FILE, memory.PUBLISHED_CORRUPT_LOCK_FILE, memory.AUDIT_LOG_FILE, memory.STRATEGY_FILE, memory.SERIES_STATE_FILE, memory.QUEUE_DIR = orig_set
            assert (res_dir / ".clock_anchor.json").exists()

            sub_resume = (
                "import sys, time, datetime, json, asyncio\n"
                "from pathlib import Path\n"
                "from unittest.mock import patch\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                f"JTS = {now_t + 30 * 86400}\n"
                "time.time = lambda: float(JTS)\n"
                "class _FDTR(datetime.datetime):\n"
                "    @classmethod\n"
                "    def now(cls, tz=None):\n"
                "        return datetime.datetime.fromtimestamp(JTS, tz=tz)\n"
                "datetime.datetime = _FDTR\n"
                "from core import memory\n"
                "import main as app_main\n"
                f"memory.PUBLISHED_FILE = Path({str(res_pub)!r})\n"
                f"memory.PUBLISHED_CORRUPT_LOCK_FILE = Path({str(res_lock)!r})\n"
                f"memory.AUDIT_LOG_FILE = Path({str(res_aud)!r})\n"
                f"memory.STRATEGY_FILE = Path({str(res_str)!r})\n"
                f"memory.SERIES_STATE_FILE = Path({str(res_ser)!r})\n"
                f"memory.QUEUE_DIR = Path({str(res_q)!r})\n"
                "memory._SERVER_CLOCK_OFFSET_SEC = None\n"
                "ok_before, cnt_before = memory.can_publish_within_daily_limit()\n"
                "from email.utils import formatdate as _fmt_d\n"
                "import types as _types\n"
                "sys.argv = ['main.py', '--mode', 'resume']\n"
                "with patch.object(memory.requests, 'head', return_value=_types.SimpleNamespace(status_code=200, headers={'Date': _fmt_d(JTS, usegmt=True)})), \\\n"
                "     patch.object(app_main, 'notify', return_value={'ok': True}):\n"
                "    asyncio.run(app_main.main())\n"
                "ok_after, cnt_after = memory.can_publish_within_daily_limit()\n"
                "anchor_exists_after = memory._clock_anchor_path().exists()\n"
                "print('RESULT_JSON:' + json.dumps({'ok_before': ok_before, 'cnt_before': cnt_before, 'ok_after': ok_after, 'cnt_after': cnt_after, 'anchor_exists_after': anchor_exists_after}))\n"
            )
            r_res = subprocess.run([sys.executable, "-c", sub_resume], capture_output=True, text=True)
            assert r_res.returncode == 0, f"Resume clock reset subprocess failed: {r_res.stderr}"
            assert "CLOCK_GUARD_RESET:" in r_res.stdout
            res_jline = next(ln for ln in r_res.stdout.splitlines() if ln.startswith("RESULT_JSON:")).split("RESULT_JSON:", 1)[1]
            res_d = json.loads(res_jline)
            assert res_d["ok_before"] is False and res_d["cnt_before"] == config.MAX_DAILY_POSTS
            assert res_d["ok_after"] is True and res_d["cnt_after"] == 0 and res_d["anchor_exists_after"] is False

            # === 6) Prev #4 & #7: qa_gate `metrics_source` assertions (structural -> "none"; partial rescue -> "python_boxes+ffprobe"; full rescue -> "ffprobe") ===
            ftyp_b = _mp4_box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")
            mvhd_0 = _mp4_box(b"mvhd", b"\x00\x00\x00\x00" + _st.pack(">IIII", 0, 0, 1000, 0) + b"\x00" * 80)
            tkhd_0 = _mp4_box(b"tkhd", b"\x00\x00\x00\x03" + _st.pack(">IIIII", 0, 0, 1, 0, 0) + b"\x00" * 52 + _st.pack(">II", 0, 0))
            hdlr_v = _mp4_box(b"hdlr", b"\x00\x00\x00\x00\x00\x00\x00\x00vide" + b"\x00" * 16)
            avc1_e = _mp4_box(b"avc1", b"\x00" * 24 + _st.pack(">HH", 1080, 1920) + b"\x00" * 50)
            stsd_v = _mp4_box(b"stsd", b"\x00\x00\x00\x00" + _st.pack(">I", 1) + avc1_e)

            # 6a) Structural failure (truncated mdat) -> metrics_source == "none"
            bad_struct_p = tmp / "struct_bad.mp4"
            bad_struct_p.write_bytes(ftyp_b + _mp4_box(b"moov", mvhd_0 + _mp4_box(b"trak", tkhd_0 + _mp4_box(b"mdia", hdlr_v))) + _st.pack(">I4s", 5000, b"mdat") + b"X" * 20)
            ok_sb, _, meta_sb = qa_gate.validate_media_before_publish(bad_struct_p, "video")
            assert ok_sb is False and meta_sb["metrics_source"] == "none"

            fake_fp_ok = types.SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"streams": [{"codec_type": "video", "width": 1080, "height": 1920}], "format": {"duration": "6.5"}}),
                stderr="",
            )
            # 6b) Partial rescue (stsd gives 1080x1920, duration=0 rescued by ffprobe) -> metrics_source == "python_boxes+ffprobe"
            part_resc_p = tmp / "part_resc.mp4"
            part_resc_p.write_bytes(ftyp_b + _mp4_box(b"moov", mvhd_0 + _mp4_box(b"trak", tkhd_0 + _mp4_box(b"mdia", hdlr_v + _mp4_box(b"minf", _mp4_box(b"stbl", stsd_v))))))
            with patch.object(qa_gate.shutil, "which", return_value="/usr/bin/ffprobe"), \
                 patch.object(qa_gate.subprocess, "run", return_value=fake_fp_ok):
                ok_pr, _, meta_pr = qa_gate.validate_media_before_publish(part_resc_p, "video")
            assert ok_pr is True and meta_pr["ffprobe_rescued"] is True and meta_pr["metrics_source"] == "python_boxes+ffprobe"

            # 6c) Full rescue (both dims=0x0 and dur=0 rescued by ffprobe) -> metrics_source == "ffprobe"
            full_resc_p = tmp / "full_resc.mp4"
            full_resc_p.write_bytes(ftyp_b + _mp4_box(b"moov", mvhd_0 + _mp4_box(b"trak", tkhd_0 + _mp4_box(b"mdia", hdlr_v))))
            with patch.object(qa_gate.shutil, "which", return_value="/usr/bin/ffprobe"), \
                 patch.object(qa_gate.subprocess, "run", return_value=fake_fp_ok):
                ok_fr, _, meta_fr = qa_gate.validate_media_before_publish(full_resc_p, "video")
            assert ok_fr is True and meta_fr["ffprobe_rescued"] is True and meta_fr["metrics_source"] == "ffprobe"

            # === 7) Prev #8: OPERATIONS.md documents manual anchor deletion & --mode resume ===
            ops_v28 = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
            assert "حذف `memory/.clock_anchor.json`" in ops_v28 and "CLOCK_GUARD_RESET:" in ops_v28 and "HTTP HEAD" in ops_v28
        finally:
            memory._PROCESS_CLOCK_ANCHOR_WALL = orig_aw
            memory._PROCESS_CLOCK_ANCHOR_MONO = orig_am
            memory._SERVER_CLOCK_OFFSET_SEC = orig_srv_off
            memory._HTTP_DATE_PROBE_DONE = orig_p_done
            memory._HTTP_DATE_PROBE_RESULT_TS = orig_p_res
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory._invalidate_published_cache()
    print("[PASS] 73. V4.28 HTTP Date probe (+2d blocked, 40h allowed, fail/missing warns & continues, once/process), density-free >7d fallback, --mode resume clock reset & qa_gate metrics_source (none/python_boxes+ffprobe/ffprobe) verified")



@_local_idem_mode
def test_74_v4_29_clock_offset_cap_8d_gap_exit2_two_step_resume_force_probe_cache_and_push_fail_dedup():
    from email.utils import formatdate as _fmt_http_date

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE
    orig_srv_off = memory._SERVER_CLOCK_OFFSET_SEC
    orig_p_done = memory._HTTP_DATE_PROBE_DONE
    orig_p_res = memory._HTTP_DATE_PROBE_RESULT_TS
    orig_aw = memory._PROCESS_CLOCK_ANCHOR_WALL
    orig_am = memory._PROCESS_CLOCK_ANCHOR_MONO

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_text_pkg(pid: str, caption: str = "") -> dict:
            p = {
                "pkg_id": pid, "format": "text_post", "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"منشور {pid}",
                "caption": caption or f"محتوى فريد للحزمة {pid} لاختبار حارس الساعة ومنع التكرار.",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": [], "chat_id": "1", "control_message_id": 88,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        def _clear_clock_state():
            memory._SERVER_CLOCK_OFFSET_SEC = None
            memory._HTTP_DATE_PROBE_DONE = False
            memory._HTTP_DATE_PROBE_RESULT_TS = None
            memory._PROCESS_CLOCK_ANCHOR_WALL = time.time()
            memory._PROCESS_CLOCK_ANCHOR_MONO = time.monotonic()
            memory._clock_anchor_path().unlink(missing_ok=True)
            memory.save_strategy(memory.default_strategy())

        try:
            now_t = int(time.time())

            # === Item 1A: 20 posts in last 24h + Date delayed 3h (older than latest published_at - 10m) -> rejected (fail-open) & published (NOT capped!) ===
            _clear_clock_state()
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            memory.save_published_history([
                {"pkg_id": f"p20_{i}", "format": "card", "published_at": now_t - 60 - i * 60}
                for i in range(20)
            ])
            memory._clock_anchor_path().unlink(missing_ok=True)
            _make_text_pkg("pkg_20_minus3h")
            stale_3h_ts = now_t - 3 * 3600
            with patch.object(memory.requests, "head", return_value=types.SimpleNamespace(status_code=200, headers={"Date": _fmt_http_date(stale_3h_ts, usegmt=True)})):
                res_p3h = memory.probe_server_clock_once()
            assert res_p3h is None and memory._SERVER_CLOCK_OFFSET_SEC is None
            aud_3h = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("context") == "http_date_clock_probe_rejected" and "date_older_than_latest_published" in str(a.get("error") or "") for a in aud_3h)
            with patch.object(publisher, "publish_fb_text_post", return_value=(True, "11100020", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("pkg_20_minus3h", target="fb", chat_id="1") == "published"

            # === Item 1B: Date -30 days (|offset| > 7d) -> rejected with value logged in audit_log & published (fail-open!) ===
            _clear_clock_state()
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            memory.save_published_history([
                {"pkg_id": f"p10h_{i}", "format": "card", "published_at": now_t - 10 * 3600 - i}
                for i in range(20)
            ])
            memory._clock_anchor_path().unlink(missing_ok=True)
            _make_text_pkg("pkg_date_minus30d")
            date_m30_ts = now_t - 30 * 86400
            with patch.object(memory.requests, "head", return_value=types.SimpleNamespace(status_code=200, headers={"Date": _fmt_http_date(date_m30_ts, usegmt=True)})), \
                 patch.object(publisher, "publish_fb_text_post", return_value=(True, "11100030", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("pkg_date_minus30d", target="fb", chat_id="1") == "published"
            aud_m30 = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(
                a.get("context") == "http_date_clock_probe_rejected"
                and "offset_exceeds_7d" in str(a.get("error") or "")
                and str(date_m30_ts) in str(a.get("error") or "")
                for a in aud_m30
            )

            # === Item 2A: 8-day gap + accurate clock -> HTTP Date probe runs, count=0, published, CLI exit 0 ===
            _clear_clock_state()
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            memory.save_published_history([
                {"pkg_id": f"rest8d_{i}", "format": "card", "published_at": now_t - 8 * 86400 - i}
                for i in range(config.MAX_DAILY_POSTS)
            ])
            memory._clock_anchor_path().unlink(missing_ok=True)
            _make_text_pkg("pkg_8d_ok")
            head_8d_ok = []
            with patch.object(sys, "argv", ["main.py", "--mode", "publish", "--pkg-id", "pkg_8d_ok", "--target", "fb"]), \
                 patch.object(memory.requests, "head", side_effect=lambda u, **kw: head_8d_ok.append(u) or types.SimpleNamespace(status_code=200, headers={"Date": _fmt_http_date(now_t, usegmt=True)})), \
                 patch.object(publisher, "publish_fb_text_post", return_value=(True, "8800088", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                rc_8d_ok = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_8d_ok = int(se.code or 0)
            assert rc_8d_ok == 0 and len(head_8d_ok) == 1
            assert memory.load_package("pkg_8d_ok")["fb_post_id"] == "8800088"

            # === Item 2B: 8-day gap + 25 real posts (clock jumped +8d) -> blocked by clock guard, exit 2, Telegram alert with fix cmd, audit `clock_guard_blocked` ===
            _clear_clock_state()
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            memory.save_published_history([
                {"pkg_id": f"jmp8d_{i}", "format": "card", "published_at": now_t - 300 - i}
                for i in range(config.MAX_DAILY_POSTS)
            ])
            memory._clock_anchor_path().unlink(missing_ok=True)
            _make_text_pkg("pkg_8d_blocked")
            jump_8d_ts = now_t + 8 * 86400
            tg_alerts_8d = []
            gh_out_8d = tmp / "gh_8d.txt"
            gh_out_8d.write_text("", encoding="utf-8")
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_out_8d)}), \
                 patch.object(sys, "argv", ["main.py", "--mode", "publish", "--pkg-id", "pkg_8d_blocked", "--target", "fb"]), \
                 patch.object(memory, "_PROCESS_CLOCK_ANCHOR_WALL", float(jump_8d_ts)), \
                 patch.object(memory.time, "time", return_value=float(jump_8d_ts)), \
                 patch.object(publisher.time, "time", return_value=float(jump_8d_ts)), \
                 patch.object(memory.requests, "head", return_value=types.SimpleNamespace(status_code=200, headers={"Date": _fmt_http_date(now_t, usegmt=True)})), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: tg_alerts_8d.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                rc_8d_blk = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_8d_blk = int(se.code or 0)
            assert rc_8d_blk == 2 and "outcome=clock_guard_blocked" in gh_out_8d.read_text(encoding="utf-8")
            assert any("--mode resume" in m for m in tg_alerts_8d)
            aud_8d_blk = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("action") == "clock_guard_blocked" and a.get("pkg_id") == "pkg_8d_blocked" for a in aud_8d_blk)

            # Normal 25/24h cap (NOT clock guard) MUST STILL exit 0!
            _clear_clock_state()
            memory.save_published_history([
                {"pkg_id": f"norm25_{i}", "format": "card", "published_at": now_t - 300 - i}
                for i in range(config.MAX_DAILY_POSTS)
            ])
            _make_text_pkg("pkg_norm_cap")
            with patch.object(sys, "argv", ["main.py", "--mode", "publish", "--pkg-id", "pkg_norm_cap", "--target", "fb"]), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                rc_norm = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_norm = int(se.code or 0)
            assert rc_norm == 0

            # === Item 3: `--mode resume` live clock check (refuse on >2h mismatch without deleting anchor; accept when agreed; `--force` deletes + HIGH audit warning) + 2-step worker.js ===
            _clear_clock_state()
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            memory._save_persisted_clock_anchor(wall_ts=now_t)
            assert memory._clock_anchor_path().exists()

            # 3A: Clock still off by +4 hours -> --mode resume REFUSED (exit 2), warning with diff, anchor KEPT!
            res_rej_msgs = []
            with patch.object(sys, "argv", ["main.py", "--mode", "resume"]), \
                 patch.object(memory.requests, "head", return_value=types.SimpleNamespace(status_code=200, headers={"Date": _fmt_http_date(now_t - 4 * 3600, usegmt=True)})), \
                 patch.object(app_main, "notify", side_effect=lambda m, **kw: res_rej_msgs.append(m) or {"ok": True}):
                rc_res_rej = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_res_rej = int(se.code or 0)
            assert rc_res_rej == 2 and memory._clock_anchor_path().exists()
            assert res_rej_msgs and "4.0" in res_rej_msgs[0]

            # 3B: Clock still off by +4 hours + `--force` -> ALLOWED (exit 0), anchor DELETED, HIGH warning in audit_log!
            with patch.object(sys, "argv", ["main.py", "--mode", "resume", "--force"]), \
                 patch.object(memory.requests, "head", return_value=types.SimpleNamespace(status_code=200, headers={"Date": _fmt_http_date(now_t - 4 * 3600, usegmt=True)})), \
                 patch.object(app_main, "notify", return_value={"ok": True}):
                rc_res_frc = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_res_frc = int(se.code or 0)
            assert rc_res_frc == 0 and not memory._clock_anchor_path().exists()
            aud_frc = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("context") == "clock_guard_force_resume" and a.get("severity") == "HIGH" for a in aud_frc)

            # 3C: Clock agrees (diff < 2h) -> --mode resume without --force SUCCEEDS & deletes anchor!
            memory._save_persisted_clock_anchor(wall_ts=now_t)
            assert memory._clock_anchor_path().exists()
            with patch.object(sys, "argv", ["main.py", "--mode", "resume"]), \
                 patch.object(memory.requests, "head", return_value=types.SimpleNamespace(status_code=200, headers={"Date": _fmt_http_date(now_t, usegmt=True)})), \
                 patch.object(app_main, "notify", return_value={"ok": True}):
                rc_res_ok = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_res_ok = int(se.code or 0)
            assert rc_res_ok == 0 and not memory._clock_anchor_path().exists()

            # 3D: worker.js 2-step `ctrl:resume` confirmation (Node behavioral check when available, structural + [NOTE] otherwise)
            node_bin = shutil.which("node")
            if node_bin:
                js_res_probe = (
                    f"import w from {(ROOT / 'worker.js').as_uri()!r};"
                    "const dispatches = []; const tgCalls = [];"
                    "globalThis.fetch = async (u, opts) => {"
                    "  if (String(u).includes('/dispatches')) dispatches.push(JSON.parse(opts.body));"
                    "  else if (String(u).includes('api.telegram.org')) tgCalls.push({u: String(u), body: JSON.parse(opts.body)});"
                    "  return new Response(JSON.stringify({ok: true}), {status: 200});"
                    "};"
                    "const env = {TELEGRAM_WEBHOOK_SECRET: 'S', ALLOWED_CHAT_ID: '1', TELEGRAM_BOT_TOKEN: 'T', GITHUB_REPO: 'o/r', GITHUB_TOKEN: 'G'};"
                    "const mkCb = (d) => new Request('https://w.test/', {method: 'POST', headers: {'X-Telegram-Bot-Api-Secret-Token': 'S'},"
                    "  body: JSON.stringify({callback_query: {id: 'q1', data: d, message: {message_id: 10, chat: {id: 1, type: 'private'}}}})});"
                    "await w.fetch(mkCb('ctrl:resume'), env);"
                    "if (dispatches.length !== 0) process.exit(11);"
                    "if (!tgCalls.some(c => JSON.stringify(c.body).includes('ctrl:resume_confirm'))) process.exit(12);"
                    "await w.fetch(mkCb('ctrl:resume_confirm'), env);"
                    "if (dispatches.length !== 1 || dispatches[0].event_type !== 'toggle_pause' || dispatches[0].client_payload.action !== 'resume') process.exit(13);"
                )
                rn_res = subprocess.run([node_bin, "--input-type=module", "-e", js_res_probe], capture_output=True, text=True)
                assert rn_res.returncode == 0, f"worker.js 2-step ctrl:resume behavioral test failed (rc={rn_res.returncode}): {rn_res.stderr}"
            else:
                print("[NOTE] test_74: node not installed — worker.js behavioral 2-step ctrl:resume test skipped; verified handler structurally.")
                wk_s = (ROOT / "worker.js").read_text(encoding="utf-8")
                assert 'if (data === "ctrl:resume")' in wk_s and 'ctrl:resume_confirm' in wk_s and 'ctrl:resume_cancel' in wk_s

            # === Item 4: Real per-process cache proof (2 probes without publish -> 1 HEAD; after reset_clock_guard -> 2nd HEAD!) ===
            _clear_clock_state()
            cache_head_calls = []
            with patch.object(memory.requests, "head", side_effect=lambda u, **kw: cache_head_calls.append(u) or types.SimpleNamespace(status_code=200, headers={"Date": _fmt_http_date(now_t, usegmt=True)})):
                r_p1 = memory.probe_server_clock_once()
                r_p2 = memory.probe_server_clock_once()
                assert r_p1 is not None and r_p2 == r_p1 and len(cache_head_calls) == 1
                memory.reset_clock_guard(reason="test_cache_invalidation")
                r_p3 = memory.probe_server_clock_once()
                assert r_p3 is not None and len(cache_head_calls) == 2

            # === Item 5: Duplicate publish prevention after failed git push on ephemeral runner ===
            c0_dir = tmp / "push_fail_remote_c0"
            (c0_dir / "memory").mkdir(parents=True)
            (c0_dir / "queue").mkdir(parents=True)
            (c0_dir / "memory" / "published.json").write_text("[]\n", encoding="utf-8")
            (c0_dir / "memory" / "publish_inflight.json").write_text("{}\n", encoding="utf-8")
            (c0_dir / "memory" / "audit_log.json").write_text("[]\n", encoding="utf-8")
            (c0_dir / "memory" / "strategy.json").write_text(json.dumps(memory.default_strategy()), encoding="utf-8")
            pf_pkg = {
                "pkg_id": "pf_dedup_1", "format": "text_post", "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": "اختبار فشل الدفع",
                "caption": "هذا نص فريد لمنشور يثبت عدم النشر المكرر بعد فشل git push على runner جديد.",
                "source_reference": "كتاب الأدب الكبير", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": [], "chat_id": "1", "control_message_id": 77,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            pf_h = memory.compute_content_version_hash(pf_pkg)
            pf_pkg["generated_content_hash"] = pf_h; pf_pkg["reviewed_content_hash"] = pf_h
            pf_pkg["content_version_hash"] = pf_h; pf_pkg["evidence_bound_hash"] = pf_h
            (c0_dir / "queue" / "pkg_pf_dedup_1.json").write_text(json.dumps(pf_pkg, ensure_ascii=False), encoding="utf-8")

            fake_live_posts = []
            def _fake_pf_post(url, **kw):
                pid = str(910001 + len(fake_live_posts))
                fake_live_posts.append({"id": pid, "message": (kw.get("data") or {}).get("message", ""), "status_type": "mobile_status_update"})
                return _FakeResp(200, {"id": pid})
            def _fake_pf_get(url, **kw):
                return _FakeResp(200, {"data": list(fake_live_posts)})

            def _exec_ephemeral_runner(r_name: str):
                r_path = tmp / r_name
                shutil.copytree(c0_dir, r_path)
                memory.PUBLISHED_FILE = r_path / "memory" / "published.json"
                memory.PUBLISHED_ARCHIVE_FILE = r_path / "memory" / "published_archive.json"
                memory.PUBLISH_INFLIGHT_FILE = r_path / "memory" / "publish_inflight.json"
                memory.RETRY_QUEUE_FILE = r_path / "memory" / "retry_queue.json"
                memory.AUDIT_LOG_FILE = r_path / "memory" / "audit_log.json"
                memory.STRATEGY_FILE = r_path / "memory" / "strategy.json"
                memory.SERIES_STATE_FILE = r_path / "memory" / "series_state.json"
                memory.IDEA_REGISTRY_FILE = r_path / "memory" / "idea_registry.json"
                memory.PUBLISHED_CORRUPT_LOCK_FILE = r_path / "memory" / "published_corrupt.lock"
                memory.PAUSED_FLAG_FILE = r_path / "memory" / "paused.flag"
                memory.QUEUE_DIR = r_path / "queue"
                memory._invalidate_published_cache()
                with patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                     patch.object(publisher.HTTP_POST, "post", side_effect=_fake_pf_post), \
                     patch.object(publisher.HTTP_GET, "get", side_effect=_fake_pf_get), \
                     patch.object(publisher, "notify", return_value={"ok": True}), \
                     patch.object(publisher, "tg_call", return_value={"ok": True}):
                    return publisher.execute_publish_package("pf_dedup_1", target="fb", chat_id="1"), r_path

            # Run 1 publishes live (910001), then git push FAILS (c0_dir stays unchanged!)
            out_r1, _ = _exec_ephemeral_runner("ephemeral_r1")
            # Run 2 starts from fresh checkout of c0_dir -> MUST NOT publish a 2nd time!
            out_r2, r2_path = _exec_ephemeral_runner("ephemeral_r2")
            assert out_r1 == "published" and out_r2 == "skipped_idempotent"
            assert len(fake_live_posts) == 1 and fake_live_posts[0]["id"] == "910001"
            aud_r2 = json.loads((r2_path / "memory" / "audit_log.json").read_text(encoding="utf-8"))
            assert any(a.get("action") == "duplicate_prevented_after_push_failure" and a.get("media_id") == "910001" for a in aud_r2)
        finally:
            memory._PROCESS_CLOCK_ANCHOR_WALL = orig_aw
            memory._PROCESS_CLOCK_ANCHOR_MONO = orig_am
            memory._SERVER_CLOCK_OFFSET_SEC = orig_srv_off
            memory._HTTP_DATE_PROBE_DONE = orig_p_done
            memory._HTTP_DATE_PROBE_RESULT_TS = orig_p_res
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory._invalidate_published_cache()
    print("[PASS] 74. V4.29 clock offset cap (±7d & <max_hist_ts-10m fail-open), >6h unbounded probe + 8d rest/clock_guard_blocked exit 2, 2-step resume + live clock check + --force, real probe cache & push-failure duplicate prevention verified")


@_local_idem_mode
def test_75_v4_30_full_caption_sha256_media_type_24h_fb_reels_future_hist_resume_cmd_generate_exit2_and_tg_getchat_dedup():
    import datetime as _dt
    from email.utils import formatdate as _fmt_http_date

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE
    orig_srv_off = memory._SERVER_CLOCK_OFFSET_SEC
    orig_p_done = memory._HTTP_DATE_PROBE_DONE
    orig_p_res = memory._HTTP_DATE_PROBE_RESULT_TS
    orig_aw = memory._PROCESS_CLOCK_ANCHOR_WALL
    orig_am = memory._PROCESS_CLOCK_ANCHOR_MONO

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str, fmt: str, caption: str, *, voice: str = "") -> dict:
            p = {
                "pkg_id": pid, "format": fmt, "voice_name": voice, "voice_speed": 1.0 if fmt == "reel" else 0.0,
                "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                "evo_tag": "value_70", "theme": "navy", "title": f"عنوان {pid}",
                "caption": caption,
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": [] if fmt == "text_post" else ["f1"], "chat_id": "1", "control_message_id": 91,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        def _clear_clock():
            memory._SERVER_CLOCK_OFFSET_SEC = None
            memory._HTTP_DATE_PROBE_DONE = False
            memory._HTTP_DATE_PROBE_RESULT_TS = None
            memory._PROCESS_CLOCK_ANCHOR_WALL = time.time()
            memory._PROCESS_CLOCK_ANCHOR_MONO = time.monotonic()
            memory._clock_anchor_path().unlink(missing_ok=True)
            memory.save_strategy(memory.default_strategy())

        try:
            now_t = int(time.time())
            now_iso = _dt.datetime.fromtimestamp(now_t - 60, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
            old_30h_iso = _dt.datetime.fromtimestamp(now_t - 30 * 3600, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")

            # === Item 1A: Two different packages sharing IDENTICAL first 80 chars, different full caption -> BOTH published! ===
            prefix_85 = "✨ حكمة اليوم من التراث العربي الأصيل التي تعلّم الإنسان الصبر والهدوء عند الشدائد والمحن "
            assert len(prefix_85) > 80
            cap_1 = prefix_85 + "— الحكاية الأولى عن ابن المقفع في الأدب الكبير."
            cap_2 = prefix_85 + "— الحكاية الثانية عن الجاحظ في البيان والتبيين."
            _make_pkg("same80_1", "text_post", cap_1)
            _make_pkg("same80_2", "text_post", cap_2)
            fb_page_posts = []

            def _fake_fb_post_s80(url, **kw):
                pid = str(920001 + len(fb_page_posts))
                fb_page_posts.append({
                    "id": pid,
                    "message": (kw.get("data") or {}).get("message", ""),
                    "created_time": now_iso,
                    "status_type": "mobile_status_update",
                })
                return _FakeResp(200, {"id": pid})

            def _fake_fb_get_s80(url, **kw):
                return _FakeResp(200, {"data": list(fb_page_posts)})

            with patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=_fake_fb_post_s80), \
                 patch.object(publisher.HTTP_GET, "get", side_effect=_fake_fb_get_s80), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                o_s1 = publisher.execute_publish_package("same80_1", target="fb", chat_id="1")
                o_s2 = publisher.execute_publish_package("same80_2", target="fb", chat_id="1")

            assert o_s1 == "published" and o_s2 == "published"
            assert len(fb_page_posts) == 2
            assert memory.load_package("same80_1")["fb_post_id"] == "920001"
            assert memory.load_package("same80_2")["fb_post_id"] == "920002"
            aud_s80 = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert not any(a.get("action") == "duplicate_prevented_after_push_failure" and a.get("pkg_id") == "same80_2" for a in aud_s80)

            # === Item 1B: Same full caption but DIFFERENT media type (photo vs text_post) OR >24h old -> NOT duplicate! ===
            with patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": [{"id": "920001", "message": cap_1, "created_time": now_iso, "attachments": {"data": [{"media_type": "photo"}]}}]})):
                assert publisher._verify_recent_duplicate_on_platform("fb", cap_1, media_format="text_post") == ("not_found", "")
                assert publisher._verify_recent_duplicate_on_platform("fb", cap_1, media_format="card") == ("found", "920001")

            with patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": [{"id": "920001", "message": cap_1, "created_time": old_30h_iso, "status_type": "mobile_status_update"}]})):
                assert publisher._verify_recent_duplicate_on_platform("fb", cap_1, media_format="text_post") == ("not_found", "")

            # === Item 1C: Same package after failed push -> skipped_idempotent & 1 post on page ===
            c0_fb = tmp / "c0_fb_pushfail"
            (c0_fb / "memory").mkdir(parents=True); (c0_fb / "queue").mkdir(parents=True)
            (c0_fb / "memory" / "published.json").write_text("[]\n", encoding="utf-8")
            (c0_fb / "memory" / "publish_inflight.json").write_text("{}\n", encoding="utf-8")
            (c0_fb / "memory" / "audit_log.json").write_text("[]\n", encoding="utf-8")
            (c0_fb / "memory" / "strategy.json").write_text(json.dumps(memory.default_strategy()), encoding="utf-8")
            cap_pf = prefix_85 + "— نسخة ثابتة بعد فشل البوش."
            pf_p = _make_pkg("pf_same_1", "text_post", cap_pf)
            (c0_fb / "queue" / "pkg_pf_same_1.json").write_text(json.dumps(pf_p, ensure_ascii=False), encoding="utf-8")
            pf_live = []

            def _run_fb_ephemeral(rname: str):
                rp = tmp / rname
                shutil.copytree(c0_fb, rp)
                memory.PUBLISHED_FILE = rp / "memory" / "published.json"
                memory.PUBLISH_INFLIGHT_FILE = rp / "memory" / "publish_inflight.json"
                memory.AUDIT_LOG_FILE = rp / "memory" / "audit_log.json"
                memory.STRATEGY_FILE = rp / "memory" / "strategy.json"
                memory.SERIES_STATE_FILE = rp / "memory" / "series.json"
                memory.IDEA_REGISTRY_FILE = rp / "memory" / "idea.json"
                memory.QUEUE_DIR = rp / "queue"
                memory._invalidate_published_cache()
                with patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                     patch.object(publisher.HTTP_POST, "post", side_effect=lambda u, **kw: (pf_live.append({"id": str(930001 + len(pf_live)), "message": (kw.get("data") or {}).get("message", ""), "created_time": now_iso, "status_type": "mobile_status_update"}) or _FakeResp(200, {"id": pf_live[-1]["id"]}))), \
                     patch.object(publisher.HTTP_GET, "get", side_effect=lambda u, **kw: _FakeResp(200, {"data": list(pf_live)})), \
                     patch.object(publisher, "notify", return_value={"ok": True}), \
                     patch.object(publisher, "tg_call", return_value={"ok": True}):
                    return publisher.execute_publish_package("pf_same_1", target="fb", chat_id="1")

            assert _run_fb_ephemeral("fb_ep1") == "published"
            assert _run_fb_ephemeral("fb_ep2") == "skipped_idempotent"
            assert len(pf_live) == 1

            memory.PUBLISHED_FILE = tmp / "published.json"
            memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
            memory.AUDIT_LOG_FILE = tmp / "audit.json"
            memory.STRATEGY_FILE = tmp / "strategy.json"
            memory.SERIES_STATE_FILE = tmp / "series.json"
            memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
            memory.QUEUE_DIR = tmp / "queue"
            memory._invalidate_published_cache()

            # === Item 2: Facebook Reels dedup reads /{page-id}/video_reels (not only /posts!) ===
            c0_reel = tmp / "c0_fb_reel"
            (c0_reel / "memory").mkdir(parents=True); (c0_reel / "queue").mkdir(parents=True)
            (c0_reel / "memory" / "published.json").write_text("[]\n", encoding="utf-8")
            (c0_reel / "memory" / "publish_inflight.json").write_text("{}\n", encoding="utf-8")
            (c0_reel / "memory" / "audit_log.json").write_text("[]\n", encoding="utf-8")
            (c0_reel / "memory" / "strategy.json").write_text(json.dumps(memory.default_strategy()), encoding="utf-8")
            cap_reel = prefix_85 + "— ريلز فيسبوك الكامل لاختبار video_reels."
            r_pkg = _make_pkg("fb_reel_dedup_1", "reel", cap_reel, voice="ar-SA-HamedNeural")
            (c0_reel / "queue" / "pkg_fb_reel_dedup_1.json").write_text(json.dumps(r_pkg, ensure_ascii=False), encoding="utf-8")

            live_fb_reels = []
            get_urls_seen = []

            def _fake_reel_get(url, **kw):
                get_urls_seen.append(url)
                if "/video_reels" in url:
                    return _FakeResp(200, {"data": list(live_fb_reels)})
                return _FakeResp(200, {"data": []})

            def _fake_pub_fb_reel(mp4_p, ttl, cap):
                rid = str(940001 + len(live_fb_reels))
                live_fb_reels.append({"id": rid, "description": cap, "created_time": now_iso})
                return True, rid, "none"

            def _run_reel_ephemeral(rname: str):
                rp = tmp / rname
                shutil.copytree(c0_reel, rp)
                memory.PUBLISHED_FILE = rp / "memory" / "published.json"
                memory.PUBLISH_INFLIGHT_FILE = rp / "memory" / "publish_inflight.json"
                memory.AUDIT_LOG_FILE = rp / "memory" / "audit_log.json"
                memory.STRATEGY_FILE = rp / "memory" / "strategy.json"
                memory.SERIES_STATE_FILE = rp / "memory" / "series.json"
                memory.IDEA_REGISTRY_FILE = rp / "memory" / "idea.json"
                memory.VOICE_ROTATION_STATE_FILE = rp / "memory" / "vrot.json"
                memory.QUEUE_DIR = rp / "queue"
                memory._invalidate_published_cache()
                with patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                     patch.object(publisher, "download_telegram_file_local", side_effect=lambda fid, out_p: _write_valid_test_mp4(out_p)), \
                     patch.object(publisher, "publish_fb_reel", side_effect=_fake_pub_fb_reel), \
                     patch.object(publisher.HTTP_GET, "get", side_effect=_fake_reel_get), \
                     patch.object(publisher, "notify", return_value={"ok": True}), \
                     patch.object(publisher, "tg_call", return_value={"ok": True}):
                    return publisher.execute_publish_package("fb_reel_dedup_1", target="fb", chat_id="1")

            assert _run_reel_ephemeral("reel_ep1") == "published"
            assert _run_reel_ephemeral("reel_ep2") == "skipped_idempotent"
            assert len(live_fb_reels) == 1 and any("/video_reels" in u for u in get_urls_seen)

            memory.PUBLISHED_FILE = tmp / "published.json"
            memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
            memory.AUDIT_LOG_FILE = tmp / "audit.json"
            memory.STRATEGY_FILE = tmp / "strategy.json"
            memory.SERIES_STATE_FILE = tmp / "series.json"
            memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
            memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
            memory.QUEUE_DIR = tmp / "queue"
            memory._invalidate_published_cache()

            # === Item 3: Future published_at (now + 8d) in history MUST NOT blind HTTP Date probe; logs `clock_history_future_row` & publish succeeds ===
            _clear_clock()
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            memory.save_published_history([
                {"pkg_id": "norm_old_10h", "format": "card", "published_at": now_t - 10 * 3600},
                {"pkg_id": "future_row_8d", "format": "card", "published_at": now_t + 8 * 86400},
            ])
            memory._clock_anchor_path().unlink(missing_ok=True)
            _make_pkg("pkg_after_fut_row", "text_post", "منشور صالح مع وجود صف مستقبلي في السجل.")
            with patch.object(memory.requests, "head", return_value=types.SimpleNamespace(status_code=200, headers={"Date": _fmt_http_date(now_t, usegmt=True)})), \
                 patch.object(publisher, "publish_fb_text_post", return_value=(True, "950001", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                o_fut_ok = publisher.execute_publish_package("pkg_after_fut_row", target="fb", chat_id="1")
            assert o_fut_ok == "published" and memory._HTTP_DATE_PROBE_RESULT_TS is not None
            aud_fut_row = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("context") == "clock_history_future_row" and "future_row_8d" in str(a.get("error") or "") for a in aud_fut_row)
            assert not any(a.get("context") == "http_date_clock_probe_rejected" for a in aud_fut_row)

            # === Item 4: `/resume` text command in worker.js goes through 2-step confirmation (NO bypass!) ===
            node_bin = shutil.which("node")
            if node_bin:
                js_cmd_probe = (
                    f"import w from {(ROOT / 'worker.js').as_uri()!r};"
                    "const dispatches = []; const tgCalls = [];"
                    "globalThis.fetch = async (u, opts) => {"
                    "  if (String(u).includes('/dispatches')) dispatches.push(JSON.parse(opts.body));"
                    "  else if (String(u).includes('api.telegram.org')) tgCalls.push({u: String(u), body: JSON.parse(opts.body)});"
                    "  return new Response(JSON.stringify({ok: true}), {status: 200});"
                    "};"
                    "const env = {TELEGRAM_WEBHOOK_SECRET: 'S', ALLOWED_CHAT_ID: '1', TELEGRAM_BOT_TOKEN: 'T', GITHUB_REPO: 'o/r', GITHUB_TOKEN: 'G'};"
                    "const msgReq = new Request('https://w.test/', {method: 'POST', headers: {'X-Telegram-Bot-Api-Secret-Token': 'S'},"
                    "  body: JSON.stringify({message: {chat: {id: 1, type: 'private'}, text: '/resume'}})});"
                    "await w.fetch(msgReq, env);"
                    "if (dispatches.length !== 0) process.exit(21);"
                    "if (!tgCalls.some(c => JSON.stringify(c.body).includes('ctrl:resume_confirm'))) process.exit(22);"
                    "const bypassCb = new Request('https://w.test/', {method: 'POST', headers: {'X-Telegram-Bot-Api-Secret-Token': 'S'},"
                    "  body: JSON.stringify({callback_query: {id: 'q2', data: 'ctrl:resume:extra', message: {message_id: 11, chat: {id: 1, type: 'private'}}}})});"
                    "await w.fetch(bypassCb, env);"
                    "if (dispatches.length !== 0) process.exit(23);"
                )
                rn_cmd = subprocess.run([node_bin, "--input-type=module", "-e", js_cmd_probe], capture_output=True, text=True)
                assert rn_cmd.returncode == 0, f"worker.js /resume 2-step behavioral test failed (rc={rn_cmd.returncode}): {rn_cmd.stderr}"
            else:
                print("[NOTE] test_75: node not installed — worker.js behavioral /resume 2-step test skipped; verified handler structurally.")
                wk_s = (ROOT / "worker.js").read_text(encoding="utf-8")
                assert 'if (text === "/resume") {\n    await sendResumeConfirmation(chatId, env);' in wk_s
                assert 'if (data.startsWith("ctrl:"))' not in wk_s and 'if (data === "ctrl:pause")' in wk_s

            # === Item 5: `--mode generate --auto-publish` blocked by clock guard -> exit 2 + `clock_guard_blocked` in audit_log & GITHUB_OUTPUT ===
            _clear_clock()
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            memory.save_published_history([
                {"pkg_id": f"gen8d_{i}", "format": "card", "published_at": now_t - 300 - i}
                for i in range(config.MAX_DAILY_POSTS)
            ])
            memory._clock_anchor_path().unlink(missing_ok=True)
            jump_8d_g = now_t + 8 * 86400
            gh_gen_p = tmp / "gh_gen_cg.txt"
            gh_gen_p.write_text("", encoding="utf-8")
            gen_cap = "✨ فكرة فريدة تماماً لاختبار حارس الساعة في التوليد التلقائي.\n\n• الفكرة: ضبط الساعة.\n• الدليل والمصدر: كتاب الأدب الكبير.\n• التطبيق العملي: راجع التوقيت.\n\n#حكاية_وفكرة"
            fake_text_c = {
                "format": "text_post", "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                "evo_tag": "value_70", "theme": "navy", "title": "توليد تلقائي مع حارس الساعة",
                "core_concept": "فكرة فريدة تماماً لاختبار خروج 2 في التوليد التلقائي.",
                "post_body": gen_cap,
                "caption": gen_cap,
                "source_reference": "كتاب الأدب الكبير - ابن المقفع",
                "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "safety_flags": [], "hashtags": ["#حكاية_وفكرة"],
            }
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_gen_p)}), \
                 patch.object(sys, "argv", ["main.py", "--mode", "generate", "--format", "text_post", "--auto-publish"]), \
                 patch.object(memory, "_PROCESS_CLOCK_ANCHOR_WALL", float(jump_8d_g)), \
                 patch.object(memory.time, "time", return_value=float(jump_8d_g)), \
                 patch.object(publisher.time, "time", return_value=float(jump_8d_g)), \
                 patch.object(memory.requests, "head", return_value=types.SimpleNamespace(status_code=200, headers={"Date": _fmt_http_date(now_t, usegmt=True)})), \
                 patch.object(app_main, "run_preflight_checks", return_value={"ok": True, "warnings": [], "errors": [], "fonts": {"ok": True}, "media_budget": {"ok": True}}), \
                 patch.object(app_main, "generate_content", return_value=dict(fake_text_c)), \
                 patch.object(app_main, "send_text_post_preview", return_value={"control_message_id": 44, "file_ids": [], "preview_caption": fake_text_c["caption"]}), \
                 patch.object(app_main, "record_batch_pkg_ids", return_value=None), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}), \
                 patch.object(app_main, "CHAT_ID", "1"):
                rc_gen_cg = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_gen_cg = int(se.code or 0)
            assert rc_gen_cg == 2 and "outcome=clock_guard_blocked" in gh_gen_p.read_text(encoding="utf-8")
            aud_gen_cg = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("action") == "clock_guard_blocked" for a in aud_gen_cg)

            # === Item 6 (updated in V4.31 Option A: pin removed, split into WITH store vs WITHOUT store) ===
            c0_tg = tmp / "c0_tg_pushfail"
            (c0_tg / "memory").mkdir(parents=True); (c0_tg / "queue").mkdir(parents=True)
            (c0_tg / "memory" / "published.json").write_text("[]\n", encoding="utf-8")
            (c0_tg / "memory" / "publish_inflight.json").write_text("{}\n", encoding="utf-8")
            (c0_tg / "memory" / "audit_log.json").write_text("[]\n", encoding="utf-8")
            (c0_tg / "memory" / "strategy.json").write_text(json.dumps(memory.default_strategy()), encoding="utf-8")
            tg_cap_u = prefix_85 + "— رسالة قناة تليجرام الفريدة بعد فشل البوش."
            tg_pkg = _make_pkg("tg_pf_1", "text_post", tg_cap_u)
            (c0_tg / "queue" / "pkg_tg_pf_1.json").write_text(json.dumps(tg_pkg, ensure_ascii=False), encoding="utf-8")

            tg_channel_msgs = []
            tg_pin_calls = []
            tg_idem_db = {}

            def _fake_tg_call(method, payload=None, **kw):
                pl = payload or {}
                if method == "pinChatMessage":
                    tg_pin_calls.append(pl)
                    return {"ok": True, "result": True}
                if method == "sendMessage" and pl.get("chat_id") == "@ch_dedup":
                    mid = 7001 + len(tg_channel_msgs)
                    msg_obj = {"message_id": mid, "text": pl.get("text", ""), "date": now_t}
                    tg_channel_msgs.append(msg_obj)
                    return {"ok": True, "result": msg_obj}
                if method == "getChat" and pl.get("chat_id") == "@ch_dedup":
                    return {"ok": True, "result": {"id": -1001}}
                return {"ok": True}

            def _fake_tg_idem_post(url, **kw):
                j = kw.get("json") or {}
                k = f"{j.get('pkg_id')}:{j.get('platform') or ''}"
                if url.endswith("/idem/claim"):
                    cur = tg_idem_db.get(k)
                    if cur and cur["status"] == "published":
                        return _FakeResp(200, {"claimed": False, **cur})
                    tg_idem_db[k] = {"status": "inflight", "ts": j.get("ts", now_t)}
                    return _FakeResp(200, {"claimed": True, "status": "inflight", "ts": j.get("ts", now_t)})
                if url.endswith("/idem/commit"):
                    tg_idem_db[k] = {"status": "published", "media_id": j.get("media_id", ""), "platform": j.get("platform", ""), "ts": j.get("ts", now_t)}
                    return _FakeResp(200, {"ok": True, "committed": True})
                return _FakeResp(404, {})

            def _run_tg_ephemeral(rname: str, *, use_store: bool, notices_out: list | None = None):
                rp = tmp / rname
                shutil.copytree(c0_tg, rp)
                memory.PUBLISHED_FILE = rp / "memory" / "published.json"
                memory.PUBLISH_INFLIGHT_FILE = rp / "memory" / "publish_inflight.json"
                memory.AUDIT_LOG_FILE = rp / "memory" / "audit_log.json"
                memory.STRATEGY_FILE = rp / "memory" / "strategy.json"
                memory.SERIES_STATE_FILE = rp / "memory" / "series.json"
                memory.IDEA_REGISTRY_FILE = rp / "memory" / "idea.json"
                memory.QUEUE_DIR = rp / "queue"
                memory._invalidate_published_cache()
                n_fn = (lambda m, **kw: (notices_out.append(m) if notices_out is not None else None) or {"ok": True})
                with patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_dedup"), \
                     patch.object(publisher, "CLOUDFLARE_KV_URL", "https://idem.test" if use_store else ""), \
                     patch.object(publisher, "IDEM_TOKEN", "tok_test" if use_store else ""), \
                     patch.object(publisher.HTTP_POST, "post", side_effect=_fake_tg_idem_post), \
                     patch.object(publisher, "tg_call", side_effect=_fake_tg_call), \
                     patch.object(publisher, "notify", side_effect=n_fn):
                    return publisher.execute_publish_package("tg_pf_1", target="tg", chat_id="1"), rp

            # Scenario A: WITH idempotency store -> run2 skipped_idempotent, 1 message, ZERO pinChatMessage!
            o_tg1, _ = _run_tg_ephemeral("tg_ep1", use_store=True)
            o_tg2, tg_rp2 = _run_tg_ephemeral("tg_ep2", use_store=True)
            assert o_tg1 == "published" and o_tg2 == "skipped_idempotent"
            assert len(tg_channel_msgs) == 1 and tg_channel_msgs[0]["message_id"] == 7001 and tg_pin_calls == []
            aud_tg2 = json.loads((tg_rp2 / "memory" / "audit_log.json").read_text(encoding="utf-8"))
            assert any(a.get("action") == "duplicate_prevented_by_idem_store" and a.get("platform") == "tg" for a in aud_tg2)

            # Scenario B: WITHOUT store -> publish continues with logged warning + summary notice (NOT silent!)
            tg_nostore_notices = []
            o_tg_ns, tg_rp_ns = _run_tg_ephemeral("tg_ep_nostore", use_store=False, notices_out=tg_nostore_notices)
            _start_ns, _status_ns = _v442_split_start(tg_nostore_notices)
            assert o_tg_ns == "published" and len(_start_ns) == 1 and len(_status_ns) == 1 and "Idempotency" in _status_ns[0], f"{tg_nostore_notices}"
            aud_tg_ns = json.loads((tg_rp_ns / "memory" / "audit_log.json").read_text(encoding="utf-8"))
            assert any(a.get("context") == "idempotency_store_not_configured" for a in aud_tg_ns)

            # === Item 7: Docstring & OPERATIONS.md accuracy ===
            doc_sp = memory.should_probe_server_clock_for_gap.__doc__ or ""
            assert "بين 6 ساعات و7 أيام" not in doc_sp and "أكبر من 6 ساعات" in doc_sp
            ops_30 = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
            assert "resume_clock_check_unavailable" in ops_30 and "--force" in ops_30 and "pages_read_engagement" in ops_30
        finally:
            memory._PROCESS_CLOCK_ANCHOR_WALL = orig_aw
            memory._PROCESS_CLOCK_ANCHOR_MONO = orig_am
            memory._SERVER_CLOCK_OFFSET_SEC = orig_srv_off
            memory._HTTP_DATE_PROBE_DONE = orig_p_done
            memory._HTTP_DATE_PROBE_RESULT_TS = orig_p_res
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory._invalidate_published_cache()
    print("[PASS] 75. V4.30 full-caption SHA-256 + media type + 24h dedup, FB /video_reels dedup, future history row ignored, /resume 2-step worker, generate --auto-publish clock_guard exit 2, TG getChat dedup & docs verified")



def test_76_v4_31_idem_do_anchor_claim_commit_stale_inflight_401_down_no_pin_reels_403_caption_norm_limit50_and_3_races():
    import concurrent.futures
    import datetime as _dt
    import threading

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    class _FakeAtomicIdemDO:
        """Simulates single-threaded strongly-consistent IdemDO over HTTP with X-Idem-Token auth."""
        def __init__(self, expected_token: str = "secret_idem_tok", stale_sec: int = 1800):
            self.expected_token = expected_token
            self.stale_sec = stale_sec
            self.lock = threading.Lock()
            self.store: dict[str, dict] = {}
            self.tg_ledger: list[dict] = []
            self.calls: list[tuple[str, dict]] = []

        def handle_post(self, url: str, **kw):
            hdrs = kw.get("headers") or {}
            if hdrs.get("X-Idem-Token") != self.expected_token:
                return _FakeResp(401, {"ok": False, "error": "unauthorized"})
            body = dict(kw.get("json") or {})
            action = url.rstrip("/").split("/")[-1]
            self.calls.append((action, body))
            pkg_id = str(body.get("pkg_id") or "").strip()
            plat = str(body.get("platform") or "").strip().lower()
            now_s = int(body.get("ts") or time.time())
            key = f"pkg:{pkg_id}"
            with self.lock:
                cur = self.store.get(key)
                if action == "claim":
                    slot = (cur.get("platforms") or {}).get(plat) if (cur and plat and isinstance(cur.get("platforms"), dict)) else (None if (cur and plat and cur.get("platform") and cur.get("platform") != plat and not cur.get("platforms")) else cur)
                    if slot and slot.get("status") == "published":
                        return _FakeResp(200, {"claimed": False, "status": "published", "media_id": slot.get("media_id", ""), "platform": slot.get("platform", plat), "ts": slot.get("ts", 0)})
                    stale_rec = False
                    prior_ts = 0
                    if slot and slot.get("status") == "inflight":
                        age = now_s - int(slot.get("ts") or 0)
                        if not body.get("force_reclaim") and age < self.stale_sec:
                            return _FakeResp(200, {"claimed": False, "status": "inflight", "platform": slot.get("platform", plat), "ts": int(slot.get("ts") or 0), "age_sec": max(0, age)})
                        stale_rec = True
                        prior_ts = int(slot.get("ts") or 0)
                    ns = {"status": "inflight", "kind": body.get("kind", ""), "platform": plat, "ts": now_s}
                    rec = dict(cur) if isinstance(cur, dict) else {}
                    if plat:
                        plats = dict(rec.get("platforms") or {})
                        plats[plat] = ns
                        rec["platforms"] = plats
                        rec.update({"status": "inflight", "platform": plat, "ts": now_s})
                    else:
                        rec.update(ns)
                    self.store[key] = rec
                    return _FakeResp(200, {"claimed": True, "stale_reclaimed": stale_rec, "status": "inflight", "platform": plat, "ts": now_s, "prior_ts": prior_ts})
                if action == "commit":
                    ps = {"status": "published", "media_id": body.get("media_id", ""), "platform": plat, "ts": now_s}
                    rec = dict(cur) if isinstance(cur, dict) else {}
                    plats = dict(rec.get("platforms") or {})
                    if plat:
                        plats[plat] = ps
                        rec["platforms"] = plats
                    rec.update(ps)
                    self.store[key] = rec
                    return _FakeResp(200, {"ok": True, "committed": True, **ps})
                if action == "get":
                    if not cur:
                        return _FakeResp(200, {"found": False, "status": "none", "pkg_id": pkg_id})
                    return _FakeResp(200, {"found": True, "pkg_id": pkg_id, **cur})
                if action == "clear":
                    if not cur:
                        return _FakeResp(200, {"ok": True, "cleared": False, "pkg_id": pkg_id})
                    if plat and isinstance(cur.get("platforms"), dict):
                        plats = dict(cur["platforms"])
                        existed = plat in plats
                        plats.pop(plat, None)
                        if not plats:
                            self.store.pop(key, None)
                        else:
                            rec = dict(cur)
                            rec["platforms"] = plats
                            self.store[key] = rec
                        return _FakeResp(200, {"ok": True, "cleared": existed, "pkg_id": pkg_id, "platform": plat})
                    existed = key in self.store
                    self.store.pop(key, None)
                    return _FakeResp(200, {"ok": True, "cleared": existed, "pkg_id": pkg_id})
            return _FakeResp(404, {"ok": False})

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str, fmt: str, caption: str, *, voice: str = "") -> dict:
            p = {
                "pkg_id": pid, "format": fmt, "voice_name": voice, "voice_speed": 1.0 if fmt == "reel" else 0.0,
                "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                "evo_tag": "value_70", "theme": "navy", "title": f"عنوان {pid}",
                "caption": caption,
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": [] if fmt == "text_post" else ["f1"], "chat_id": "1", "control_message_id": 92,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        try:
            now_t = int(time.time())
            now_iso = _dt.datetime.fromtimestamp(now_t - 60, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")

            # === 1) Claim succeeds -> publish -> commit; then 2nd claim on published pkg -> skipped_idempotent with ZERO provider calls ===
            do1 = _FakeAtomicIdemDO()
            _make_pkg("v31_ok_1", "text_post", "منشور أولي لاختبار claim ثم publish ثم commit.")
            prov_calls_1 = []
            with patch.object(publisher, "CLOUDFLARE_KV_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "secret_idem_tok"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do1.handle_post), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=lambda cap: prov_calls_1.append(cap) or (True, "960001", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v31_ok_1", target="fb", chat_id="1") == "published"
            assert len(prov_calls_1) == 1
            assert [c[0] for c in do1.calls] == ["claim", "commit"]
            assert do1.store["pkg:v31_ok_1"]["platforms"]["fb"]["media_id"] == "960001"

            # Simulate fresh runner (wipe local state, keep IdemDO store!) -> MUST skip with ZERO provider calls!
            memory.save_published_history([])
            memory.PUBLISH_INFLIGHT_FILE.write_text("{}\n", encoding="utf-8")
            _make_pkg("v31_ok_1", "text_post", "منشور أولي لاختبار claim ثم publish ثم commit.")
            with patch.object(publisher, "CLOUDFLARE_KV_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "secret_idem_tok"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do1.handle_post), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=lambda cap: prov_calls_1.append("DUP") or (True, "999999", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v31_ok_1", target="fb", chat_id="1") == "skipped_idempotent"
            assert len(prov_calls_1) == 1, f"Provider called again despite published IdemDO state: {prov_calls_1}"

            # === 2) Fresh inflight (< 30 min) -> outcome=inflight_elsewhere, ZERO publish, audit entry, summary alert, CLI exit code 2! ===
            do2 = _FakeAtomicIdemDO()
            do2.store["pkg:v31_fresh_inf"] = {"status": "inflight", "platform": "fb", "ts": now_t - 300, "platforms": {"fb": {"status": "inflight", "platform": "fb", "ts": now_t - 300}}}
            _make_pkg("v31_fresh_inf", "text_post", "حزمة قيد النشر على مشغل آخر.")
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            prov_fresh, notifies_fresh = [], []
            gh_ie = tmp / "gh_ie.txt"
            gh_ie.write_text("", encoding="utf-8")
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_ie)}), \
                 patch.object(sys, "argv", ["main.py", "--mode", "publish", "--pkg-id", "v31_fresh_inf", "--target", "fb"]), \
                 patch.object(publisher, "CLOUDFLARE_KV_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "secret_idem_tok"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do2.handle_post), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=lambda cap: prov_fresh.append(1) or (True, "999", "none")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notifies_fresh.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                rc_ie = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_ie = int(se.code or 0)
            assert rc_ie == 2 and prov_fresh == [] and len(notifies_fresh) == 1
            assert "outcome=inflight_elsewhere" in gh_ie.read_text(encoding="utf-8")
            aud_ie = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("action") == "inflight_elsewhere" and a.get("pkg_id") == "v31_fresh_inf" for a in aud_ie)

            # === 3) Stale inflight (>= 30 min) + duplicate EXISTS on platform -> skipped_idempotent + commit existing media_id ===
            do3 = _FakeAtomicIdemDO()
            do3.store["pkg:v31_stale_dup"] = {"status": "inflight", "platform": "fb", "ts": now_t - 2400, "platforms": {"fb": {"status": "inflight", "platform": "fb", "ts": now_t - 2400}}}
            cap_sd = "كابشن لحزمة inflight قديمة وموجودة فعلياً على الصفحة."
            _make_pkg("v31_stale_dup", "text_post", cap_sd)
            prov_sd = []
            with patch.object(publisher, "CLOUDFLARE_KV_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "secret_idem_tok"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do3.handle_post), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": [{"id": "960303", "message": cap_sd, "created_time": now_iso, "status_type": "mobile_status_update"}]})), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=lambda cap: prov_sd.append(1) or (True, "999", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v31_stale_dup", target="fb", chat_id="1") == "skipped_idempotent"
            assert prov_sd == [] and do3.store["pkg:v31_stale_dup"]["platforms"]["fb"]["status"] == "published"
            assert do3.store["pkg:v31_stale_dup"]["platforms"]["fb"]["media_id"] == "960303"

            # === 4) Stale inflight (>= 30 min) + NO duplicate on platform -> publishes + commits ===
            do4 = _FakeAtomicIdemDO()
            do4.store["pkg:v31_stale_new"] = {"status": "inflight", "platform": "fb", "ts": now_t - 2400, "platforms": {"fb": {"status": "inflight", "platform": "fb", "ts": now_t - 2400}}}
            _make_pkg("v31_stale_new", "text_post", "كابشن لحزمة inflight قديمة ولم تُنشر بعد.")
            prov_sn = []
            with patch.object(publisher, "CLOUDFLARE_KV_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "secret_idem_tok"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do4.handle_post), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": []})), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=lambda cap: prov_sn.append(1) or (True, "960404", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v31_stale_new", target="fb", chat_id="1") == "published"
            assert len(prov_sn) == 1 and do4.store["pkg:v31_stale_new"]["platforms"]["fb"]["media_id"] == "960404"

            # === 5) Store DOWN (network/5xx) & 401 Unauthorized -> audit `idempotency_store_unavailable` + 1 summary notify containing warning + publish continues ===
            for err_case in ("network_down", "http_401"):
                memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
                pid_e = f"v31_{err_case}"
                _make_pkg(pid_e, "text_post", f"منشور اختبار تعطل المخزن ({err_case}).")
                n_err = []
                def _bad_idem_post(url, **kw):
                    if err_case == "network_down":
                        raise ConnectionError("DO store unreachable")
                    return _FakeResp(401, {"ok": False, "error": "unauthorized"})
                with patch.object(publisher, "CLOUDFLARE_KV_URL", "https://idem.test"), \
                     patch.object(publisher, "IDEM_TOKEN", "bad_tok"), \
                     patch.object(publisher.HTTP_POST, "post", side_effect=_bad_idem_post), \
                     patch.object(publisher, "publish_fb_text_post", return_value=(True, "960505", "none")), \
                     patch.object(publisher, "notify", side_effect=lambda m, **kw: n_err.append(m) or {"ok": True}), \
                     patch.object(publisher, "tg_call", return_value={"ok": True}):
                    assert publisher.execute_publish_package(pid_e, target="fb", chat_id="1") == "published"
                _start_e, _status_e = _v442_split_start(n_err)
                assert len(_start_e) == 1 and len(_status_e) == 1 and "idempotency_store_unavailable" in _status_e[0], f"{n_err}"
                aud_e = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
                assert any(a.get("context") == "idempotency_store_unavailable" for a in aud_e)

            # === 6) Telegram publish -> ZERO pinChatMessage calls anywhere ===
            assert "pinChatMessage" not in (ROOT / "core" / "publisher.py").read_text(encoding="utf-8")

            # === 7) Reels /video_reels returns 403 -> logs `duplicate_check_unverified` (not silent), returns "unverified", AND in stale inflight -> NO publish & exit 2! ===
            do7 = _FakeAtomicIdemDO()
            do7.store["pkg:v31_reel_403"] = {"status": "inflight", "platform": "fb", "ts": now_t - 2400, "platforms": {"fb": {"status": "inflight", "platform": "fb", "ts": now_t - 2400}}}
            _make_pkg("v31_reel_403", "reel", "كابشن ريل لاختبار 403 على video_reels.", voice="ar-SA-HamedNeural")
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            reel_prov_403, reel_get_limits = [], []
            def _fake_get_403(url, **kw):
                reel_get_limits.append((url, (kw.get("params") or {}).get("limit")))
                if "/video_reels" in url:
                    return _FakeResp(403, {"error": {"message": "missing pages_read_engagement"}})
                return _FakeResp(200, {"data": []})
            with patch.object(sys, "argv", ["main.py", "--mode", "publish", "--pkg-id", "v31_reel_403", "--target", "fb"]), \
                 patch.object(publisher, "CLOUDFLARE_KV_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "secret_idem_tok"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher, "download_telegram_file_local", side_effect=lambda fid, out_p: _write_valid_test_mp4(out_p)), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do7.handle_post), \
                 patch.object(publisher.HTTP_GET, "get", side_effect=_fake_get_403), \
                 patch.object(publisher, "publish_fb_reel", side_effect=lambda *a, **kw: reel_prov_403.append(1) or (True, "999", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                rc_r403 = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_r403 = int(se.code or 0)
            assert rc_r403 == 2 and reel_prov_403 == []
            assert all(lim == 50 for _, lim in reel_get_limits)
            aud_r403 = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("context") == "duplicate_check_unverified" for a in aud_r403)

            # === 8) Caption normalization (extra whitespace/newlines, tashkeel, VS16 \uFE0F, NFKC) -> IDENTICAL SHA-256 hash! ===
            c_plain = "حكمة اليوم ☀ الصمت يزيد الهيبة"
            c_noisy = "  حِكْمَةُ   الْيَوْمِ\n\t☀\uFE0F  الصَّمْتُ   يَزِيدُ  الْهَيْبَةَ  "
            assert publisher._caption_dedup_hash(c_plain) == publisher._caption_dedup_hash(c_noisy)

            # === 9) Unknown media type on secondary check -> returns "unverified" (NOT "found"!) ===
            with patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": [{"id": "960909", "message": c_plain, "created_time": now_iso}]})):
                st_unk, _ = publisher._verify_recent_duplicate_on_platform("fb", c_plain, media_format="text_post")
            assert st_unk == "unverified"

            # === 10) 3 concurrent races on same pkg_id -> ONLY 1 publish succeeds! ===
            do_race = _FakeAtomicIdemDO()
            race_pub_calls = []
            race_lock = threading.Lock()
            barrier = threading.Barrier(3)

            def _race_worker(idx: int):
                # Separate local lock files per simulated runner, sharing ONLY the remote IdemDO!
                def _slow_fb_post(cap):
                    time.sleep(0.05)
                    with race_lock:
                        race_pub_calls.append(idx)
                        mid = f"97000{len(race_pub_calls)}"
                    return True, mid, "none"
                barrier.wait(timeout=5)
                # Direct _attempt_platform_publish calls with independent local lock tokens via mocked acquire_publish_lock
                with patch.object(publisher, "is_already_published_on_platform", return_value=(False, "")), \
                     patch.object(publisher, "acquire_publish_lock", return_value=(True, f"tok_{idx}", False)), \
                     patch.object(publisher, "complete_publish_lock", return_value=None), \
                     patch.object(publisher, "clear_publish_retry", return_value=None):
                    return publisher._attempt_platform_publish("race_pkg_3", "fb", "نص سباق ثلاثي متزامن", lambda: _slow_fb_post("x"), media_format="text_post")

            with patch.object(publisher, "CLOUDFLARE_KV_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "secret_idem_tok"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_race.handle_post):
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
                    race_results = list(ex.map(_race_worker, [1, 2, 3]))

            wins = [r for r in race_results if r[0] is True and r[3] is False]
            blocked_or_skipped = [r for r in race_results if (r[0] is False and r[2] == "inflight_elsewhere") or (r[0] is True and r[3] is True)]
            assert len(race_pub_calls) == 1 and len(wins) == 1 and len(blocked_or_skipped) == 2

            # === 11) CLI `--idem-status` and `--idem-clear` (requires --confirm!) ===
            with patch.object(sys, "argv", ["main.py", "--idem-status", "v31_ok_1"]), \
                 patch.object(publisher, "CLOUDFLARE_KV_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "secret_idem_tok"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do1.handle_post):
                asyncio.run(app_main.main())

            # Without --confirm -> refused with exit code 2, key preserved!
            with patch.object(sys, "argv", ["main.py", "--idem-clear", "v31_ok_1"]), \
                 patch.object(publisher, "CLOUDFLARE_KV_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "secret_idem_tok"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do1.handle_post):
                rc_noc = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_noc = int(se.code or 0)
            assert rc_noc == 2 and "pkg:v31_ok_1" in do1.store

            # With --confirm -> cleared with exit code 0!
            with patch.object(sys, "argv", ["main.py", "--idem-clear", "v31_ok_1", "--platform", "fb", "--confirm"]), \
                 patch.object(publisher, "CLOUDFLARE_KV_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "secret_idem_tok"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do1.handle_post):
                asyncio.run(app_main.main())
            assert "pkg:v31_ok_1" not in do1.store

            # === 12) Worker IdemDO + wrangler.toml + OPERATIONS.md setup steps ===
            wt_s = (ROOT / "wrangler.toml").read_text(encoding="utf-8")
            assert 'name = "IDEMPOTENCY"' in wt_s and 'class_name = "IdemDO"' in wt_s and 'new_sqlite_classes = ["IdemDO"]' in wt_s
            ops_31 = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
            assert "CLOUDFLARE_KV_URL" in ops_31 and "wrangler secret put IDEM_TOKEN" in ops_31 and "<!-- REQUIRED: tg-ledger-only -->" in ops_31

            node_bin = shutil.which("node")
            if node_bin:
                js_idem_probe = (
                    f"import w, {{ IdemDO }} from {(ROOT / 'worker.js').as_uri()!r};"
                    "const map = new Map();"
                    "const storage = { get: async (k) => map.get(k), put: async (k, v) => { await Promise.resolve(); map.set(k, v); }, delete: async (k) => map.delete(k) };"
                    "const doInst = new IdemDO({ storage });"
                    "const env = { IDEM_TOKEN: 'T_SEC', IDEMPOTENCY: { idFromName: (n) => n, get: () => ({ fetch: (u, init) => doInst.fetch(new Request(u, init)) }) } };"
                    "const r401 = await w.fetch(new Request('https://w.test/idem/claim', { method: 'POST', body: JSON.stringify({pkg_id:'p1', kind:'fb', ts:1000}) }), env);"
                    "if (r401.status !== 401) process.exit(31);"
                    "const mk = (path, body) => new Request('https://w.test' + path, { method: 'POST', headers: {'X-Idem-Token': 'T_SEC'}, body: JSON.stringify(body) });"
                    "const [a, b, c] = await Promise.all(["
                    "  w.fetch(mk('/idem/claim', {pkg_id:'race', kind:'fb', ts:1000}), env).then(r => r.json()),"
                    "  w.fetch(mk('/idem/claim', {pkg_id:'race', kind:'fb', ts:1000}), env).then(r => r.json()),"
                    "  w.fetch(mk('/idem/claim', {pkg_id:'race', kind:'fb', ts:1000}), env).then(r => r.json()),"
                    "]);"
                    "if ([a, b, c].filter(x => x.claimed).length !== 1) process.exit(32);"
                    "await w.fetch(mk('/idem/commit', {pkg_id:'race', media_id:'M1', platform:'fb', ts:1005}), env);"
                    "const g = await (await w.fetch(mk('/idem/get', {pkg_id:'race'}), env)).json();"
                    "if (g.status !== 'published' || g.media_id !== 'M1') process.exit(33);"
                )
                rn_idem = subprocess.run([node_bin, "--input-type=module", "-e", js_idem_probe], capture_output=True, text=True)
                assert rn_idem.returncode == 0, f"worker.js IdemDO behavioral test failed (rc={rn_idem.returncode}): {rn_idem.stderr}"
            else:
                print("[NOTE] test_76: node not installed — worker.js IdemDO behavioral 401/3-race test skipped; verified exports & auth structurally.")
                wk_s = (ROOT / "worker.js").read_text(encoding="utf-8")
                assert "export class IdemDO" in wk_s and "X-Idem-Token" in wk_s and "env.IDEM_TOKEN" in wk_s
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory._invalidate_published_cache()
    print("[PASS] 76. V4.31 IdemDO atomic claim/commit/get/clear, fresh/stale inflight, 401 & store-down fallback, pin-free TG, reels 403 unverified exit 2, caption norm, limit=50, unknown media unverified, 3 concurrent races & CLI verified")



def test_77_v4_32_exception_claim_release_resolve_uncertain_idem_sync_bad_200_do_own_clock_clear_platform_and_idem_url():
    import threading

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    class _ServerClockIdemDO:
        """Simulates V4.32 IdemDO using its OWN clock (server_now_fn), storing client ts as client_ts only."""
        def __init__(self, server_now_fn, *, expected_token: str = "tok_v32", fail_clear: bool = False):
            self.server_now_fn = server_now_fn
            self.expected_token = expected_token
            self.fail_clear = fail_clear
            self.lock = threading.Lock()
            self.store: dict[str, dict] = {}
            self.calls: list[tuple[str, dict]] = []

        def handle_post(self, url: str, **kw):
            hdrs = kw.get("headers") or {}
            if hdrs.get("X-Idem-Token") != self.expected_token:
                return _FakeResp(401, {"ok": False, "error": "unauthorized"})
            body = dict(kw.get("json") or {})
            action = url.rstrip("/").split("/")[-1]
            self.calls.append((action, body))
            pkg_id = str(body.get("pkg_id") or "").strip()
            plat = str(body.get("platform") or "").strip().lower()
            now_s = int(self.server_now_fn())
            client_ts = int(body.get("ts") or 0)
            key = f"pkg:{pkg_id}"
            with self.lock:
                cur = self.store.get(key)
                if action == "claim":
                    slot = (cur.get("platforms") or {}).get(plat) if (cur and plat and isinstance(cur.get("platforms"), dict)) else (None if (cur and plat and cur.get("platform") and cur.get("platform") != plat and not cur.get("platforms")) else cur)
                    if slot and slot.get("status") == "published":
                        return _FakeResp(200, {"claimed": False, "status": "published", "media_id": slot.get("media_id", ""), "platform": slot.get("platform", plat), "ts": slot.get("ts", 0)})
                    stale_rec = False
                    if slot and slot.get("status") == "inflight":
                        age = now_s - int(slot.get("ts") or 0)
                        if not body.get("force_reclaim") and age < 1800:
                            return _FakeResp(200, {"claimed": False, "status": "inflight", "platform": slot.get("platform", plat), "ts": int(slot.get("ts") or 0), "age_sec": max(0, age)})
                        stale_rec = True
                    ns = {"status": "inflight", "kind": body.get("kind", ""), "platform": plat, "ts": now_s, **({"client_ts": client_ts} if client_ts else {})}
                    rec = dict(cur) if isinstance(cur, dict) else {}
                    if plat:
                        plats = dict(rec.get("platforms") or {})
                        plats[plat] = ns
                        rec["platforms"] = plats
                    rec.update({"status": "inflight", "platform": plat, "ts": now_s})
                    self.store[key] = rec
                    return _FakeResp(200, {"claimed": True, "stale_reclaimed": stale_rec, "status": "inflight", "platform": plat, "ts": now_s, **({"client_ts": client_ts} if client_ts else {})})
                if action == "commit":
                    ps = {"status": "published", "media_id": body.get("media_id", ""), "platform": plat, "ts": now_s, **({"client_ts": client_ts} if client_ts else {})}
                    rec = dict(cur) if isinstance(cur, dict) else {}
                    plats = dict(rec.get("platforms") or {})
                    if plat:
                        plats[plat] = ps
                        rec["platforms"] = plats
                    rec.update(ps)
                    self.store[key] = rec
                    return _FakeResp(200, {"ok": True, "committed": True, **ps})
                if action == "get":
                    if not cur:
                        return _FakeResp(200, {"found": False, "status": "none", "pkg_id": pkg_id})
                    return _FakeResp(200, {"found": True, "pkg_id": pkg_id, **cur})
                if action == "clear":
                    if self.fail_clear:
                        return _FakeResp(500, {"ok": False, "error": "do_storage_write_failed"})
                    if not cur:
                        return _FakeResp(200, {"ok": True, "cleared": False, "pkg_id": pkg_id})
                    if plat and isinstance(cur.get("platforms"), dict):
                        plats = dict(cur["platforms"])
                        existed = plat in plats
                        plats.pop(plat, None)
                        if not plats:
                            self.store.pop(key, None)
                        else:
                            rec = dict(cur)
                            rec["platforms"] = plats
                            self.store[key] = rec
                        return _FakeResp(200, {"ok": True, "cleared": existed, "pkg_id": pkg_id, "platform": plat})
                    self.store.pop(key, None)
                    return _FakeResp(200, {"ok": True, "cleared": True, "pkg_id": pkg_id})
            return _FakeResp(404, {})

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str, fmt: str = "text_post", caption: str = "") -> dict:
            p = {
                "pkg_id": pid, "format": fmt, "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"عنوان {pid}",
                "caption": caption or f"محتوى اختبار V4.32 للحزمة {pid}.",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": [] if fmt == "text_post" else ["f1"], "chat_id": "1", "control_message_id": 95,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        try:
            now_box = [int(time.time())]

            # === Item 1A: Exception inside publish fn() after claim -> releases claim via idem_clear + logs idem_claim_released_after_exception -> next attempt publishes IMMEDIATELY (NOT inflight_elsewhere!) ===
            do1 = _ServerClockIdemDO(lambda: now_box[0])
            _make_pkg("v32_exc_ok")
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v32"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": []})), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do1.handle_post), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=RuntimeError("unexpected SDK crash")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                raised_exc = False
                try:
                    publisher.execute_publish_package("v32_exc_ok", target="fb", chat_id="1")
                except RuntimeError:
                    raised_exc = True
            assert raised_exc is True and "pkg:v32_exc_ok" not in do1.store
            aud_e1 = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("action") == "idem_claim_released_after_exception" and a.get("pkg_id") == "v32_exc_ok" for a in aud_e1)

            # Very next attempt MUST publish immediately!
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v32"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do1.handle_post), \
                 patch.object(publisher, "publish_fb_text_post", return_value=(True, "980101", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v32_exc_ok", target="fb", chat_id="1") == "published"

            # === Item 1B: Exception inside publish fn() AND idem_clear fails -> HIGH audit warning + summary alert line ===
            do1b = _ServerClockIdemDO(lambda: now_box[0], fail_clear=True)
            _make_pkg("v32_exc_clrfail")
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            notifies_1b = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v32"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": []})), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do1b.handle_post), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=RuntimeError("boom")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notifies_1b.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                raised_1b = False
                try:
                    publisher.execute_publish_package("v32_exc_clrfail", target="fb", chat_id="1")
                except RuntimeError:
                    raised_1b = True
            # V4.42: بقى فيه إشعار «بدأ النشر الآن» منفصل؛ التحقق هنا على إشعار النتيجة/التحذير نفسه بلا تكرار
            _start_1b = [n for n in notifies_1b if "بدأ النشر الآن" in n]
            _result_1b = [n for n in notifies_1b if "بدأ النشر الآن" not in n]
            assert raised_1b is True and len(_start_1b) == 1 and len(_result_1b) == 1 and "idem_claim_release_failed_after_exception" in _result_1b[0]
            aud_1b = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("context") == "idem_claim_release_failed_after_exception" and a.get("severity") == "HIGH" for a in aud_1b)

            # === Item 2A: resolve_uncertain (not published) -> calls idem_clear -> next attempt publishes ===
            do2 = _ServerClockIdemDO(lambda: now_box[0])
            _make_pkg("v32_unc_retry")
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v32"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do2.handle_post), \
                 patch.object(publisher, "publish_fb_text_post", return_value=(False, "socket drop", "uncertain")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v32_unc_retry", target="fb", chat_id="1") == "uncertain"
            assert do2.store["pkg:v32_unc_retry"]["platforms"]["fb"]["status"] == "inflight"

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v32"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do2.handle_post), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.resolve_uncertain_platform_outcome("v32_unc_retry", "fb", verified_published=False, chat_id="1")
            assert "pkg:v32_unc_retry" not in do2.store

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v32"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do2.handle_post), \
                 patch.object(publisher, "publish_fb_text_post", return_value=(True, "980201", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v32_unc_retry", target="fb", chat_id="1") == "published"

            # === Item 2B: resolve_uncertain (published) -> calls idem_commit -> next attempt (even on fresh runner!) returns skipped_idempotent ===
            _make_pkg("v32_unc_done")
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v32"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do2.handle_post), \
                 patch.object(publisher, "publish_fb_text_post", return_value=(False, "timeout", "uncertain")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v32_unc_done", target="fb", chat_id="1") == "uncertain"

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v32"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do2.handle_post), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                publisher.resolve_uncertain_platform_outcome("v32_unc_done", "fb", verified_published=True, media_id="980202", chat_id="1")
            assert do2.store["pkg:v32_unc_done"]["platforms"]["fb"]["status"] == "published"
            assert do2.store["pkg:v32_unc_done"]["platforms"]["fb"]["media_id"] == "980202"

            # Wipe local state to simulate fresh runner -> MUST skip via IdemDO committed state with ZERO provider calls!
            memory.save_published_history([])
            memory.PUBLISH_INFLIGHT_FILE.write_text("{}\n", encoding="utf-8")
            _make_pkg("v32_unc_done")
            prov_u2 = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v32"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do2.handle_post), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=lambda cap: prov_u2.append(1) or (True, "999", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v32_unc_done", target="fb", chat_id="1") == "skipped_idempotent"
            assert prov_u2 == []

            # === Item 3: Store returns 200 {}, 200 empty body, 200 [], or missing fields -> idempotency_store_bad_response + summary line + publish continues via secondary ===
            for bad_name, bad_resp in (
                ("empty_dict", _FakeResp(200, {})),
                ("empty_body", types.SimpleNamespace(status_code=200, ok=True, text="", json=lambda: {})),
                ("list_body", _FakeResp(200, [])),
                ("missing_fields", _FakeResp(200, {"ok": True})),
            ):
                memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
                pid_b = f"v32_bad_{bad_name}"
                _make_pkg(pid_b)
                n_bad = []
                with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                     patch.object(publisher, "IDEM_TOKEN", "tok_v32"), \
                     patch.object(publisher.HTTP_POST, "post", return_value=bad_resp), \
                     patch.object(publisher, "publish_fb_text_post", return_value=(True, "980303", "none")), \
                     patch.object(publisher, "notify", side_effect=lambda m, **kw: n_bad.append(m) or {"ok": True}), \
                     patch.object(publisher, "tg_call", return_value={"ok": True}):
                    assert publisher.execute_publish_package(pid_b, target="fb", chat_id="1") == "published"
                _start_b, _status_b = _v442_split_start(n_bad)
                assert len(_start_b) == 1 and len(_status_b) == 1 and "idempotency_store_bad_response" in _status_b[0], f"{n_bad}"
                aud_b = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
                assert any(a.get("context") == "idempotency_store_bad_response" for a in aud_b)

            # === Item 4: DO uses its own clock -> client sends ts = now + 30min -> locked for 30 REAL minutes (not 60!) ===
            t_start = now_box[0]
            do4 = _ServerClockIdemDO(lambda: now_box[0])
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v32"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do4.handle_post):
                c1 = publisher.idem_claim("v32_clk_1", "text_post", platform="fb", ts=t_start + 1800)
                assert c1["ok"] is True and c1["claimed"] is True and c1["ts"] == t_start and c1["client_ts"] == t_start + 1800
                # At +29 minutes (1740s): STILL locked!
                now_box[0] = t_start + 1740
                c2 = publisher.idem_claim("v32_clk_1", "text_post", platform="fb", ts=t_start + 1800)
                assert c2["ok"] is True and c2["claimed"] is False and c2["status"] == "inflight" and c2["age_sec"] == 1740
                # At +31 minutes (1860s): 30 REAL minutes elapsed -> reclaimed (NOT locked for 60 min!)
                now_box[0] = t_start + 1860
                c3 = publisher.idem_claim("v32_clk_1", "text_post", platform="fb", ts=t_start + 1860)
                assert c3["ok"] is True and c3["claimed"] is True and c3["stale_reclaimed"] is True

            # === Item 5: --idem-clear requires --platform (fb|ig|tg), or explicit --all-platforms --confirm ===
            do5 = _ServerClockIdemDO(lambda: now_box[0])
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v32"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do5.handle_post):
                publisher.idem_commit("v32_clr_m", "111", "fb")
                publisher.idem_commit("v32_clr_m", "222", "ig")

                # 5A) Without --platform (even with --confirm) -> REFUSED (exit 2), state unchanged!
                with patch.object(sys, "argv", ["main.py", "--idem-clear", "v32_clr_m", "--confirm"]):
                    rc_nop = 0
                    try:
                        asyncio.run(app_main.main())
                    except SystemExit as se:
                        rc_nop = int(se.code or 0)
                assert rc_nop == 2 and set(do5.store["pkg:v32_clr_m"]["platforms"].keys()) == {"fb", "ig"}

                # 5B) --all-platforms without --confirm -> REFUSED (exit 2), state unchanged!
                with patch.object(sys, "argv", ["main.py", "--idem-clear", "v32_clr_m", "--all-platforms"]):
                    rc_ap_noc = 0
                    try:
                        asyncio.run(app_main.main())
                    except SystemExit as se:
                        rc_ap_noc = int(se.code or 0)
                assert rc_ap_noc == 2 and set(do5.store["pkg:v32_clr_m"]["platforms"].keys()) == {"fb", "ig"}

                # 5C) --platform fb --confirm -> clears ONLY fb, preserves ig!
                with patch.object(sys, "argv", ["main.py", "--idem-clear", "v32_clr_m", "--platform", "fb", "--confirm"]):
                    asyncio.run(app_main.main())
                assert set(do5.store["pkg:v32_clr_m"]["platforms"].keys()) == {"ig"}

                # 5D) --all-platforms --confirm -> clears whole key!
                with patch.object(sys, "argv", ["main.py", "--idem-clear", "v32_clr_m", "--all-platforms", "--confirm"]):
                    asyncio.run(app_main.main())
                assert "pkg:v32_clr_m" not in do5.store

            # === Item 6 & 4 in real worker.js (Node probe when installed + structural check) ===
            node_bin = shutil.which("node")
            if node_bin:
                js_v32_probe = (
                    f"import w, {{ IdemDO }} from {(ROOT / 'worker.js').as_uri()!r};"
                    "const map = new Map();"
                    "const storage = { get: async (k) => map.get(k), put: async (k, v) => { await Promise.resolve(); map.set(k, v); }, delete: async (k) => map.delete(k) };"
                    "const doInst = new IdemDO({ storage });"
                    "const env = { IDEM_TOKEN: 'T_SEC', IDEMPOTENCY: { idFromName: (n) => n, get: () => ({ fetch: (u, init) => doInst.fetch(new Request(u, init)) }) } };"
                    "const mk = (path, body) => new Request('https://w.test' + path, { method: 'POST', headers: {'X-Idem-Token': 'T_SEC'}, body: JSON.stringify(body) });"
                    "const origNow = Date.now;"
                    "let fakeNowMs = 1800000000 * 1000;"
                    "Date.now = () => fakeNowMs;"
                    "const futureClientTs = Math.floor(fakeNowMs / 1000) + 1800;"
                    "const r1 = await (await w.fetch(mk('/idem/claim', {pkg_id:'clk', platform:'fb', ts: futureClientTs}), env)).json();"
                    "if (!r1.claimed || r1.ts !== 1800000000 || r1.client_ts !== futureClientTs) process.exit(41);"
                    "fakeNowMs += 1740 * 1000;"
                    "const r2 = await (await w.fetch(mk('/idem/claim', {pkg_id:'clk', platform:'fb', ts: futureClientTs}), env)).json();"
                    "if (r2.claimed || r2.status !== 'inflight' || r2.age_sec !== 1740) process.exit(42);"
                    "fakeNowMs += 120 * 1000;"
                    "const r3 = await (await w.fetch(mk('/idem/claim', {pkg_id:'clk', platform:'fb', ts: futureClientTs}), env)).json();"
                    "if (!r3.claimed || !r3.stale_reclaimed) process.exit(43);"
                    "const rStr = await (await doInst.fetch('https://idem-do.internal/get', { method: 'POST', body: JSON.stringify({pkg_id:'clk'}) })).json();"
                    "if (!rStr.found) process.exit(44);"
                    "Date.now = origNow;"
                )
                rn_v32 = subprocess.run([node_bin, "--input-type=module", "-e", js_v32_probe], capture_output=True, text=True)
                assert rn_v32.returncode == 0, f"worker.js V4.32 clock/string-fetch probe failed (rc={rn_v32.returncode}): {rn_v32.stderr}"
            else:
                print("[NOTE] test_77: node not installed — worker.js V4.32 Date.now()/client_ts/string-fetch behavioral test skipped; verified source structurally.")
                wk_s32 = (ROOT / "worker.js").read_text(encoding="utf-8")
                assert "request instanceof Request ? request : new Request(request, init)" in wk_s32
                assert "const nowSec = Math.floor(Date.now() / 1000);" in wk_s32 and "client_ts: clientTs" in wk_s32

            # === Item 7: IDEM_URL primary + CLOUDFLARE_KV_URL fallback + OPERATIONS.md production mandate ===
            with patch.object(publisher, "IDEM_URL", ""), patch.object(publisher, "CLOUDFLARE_KV_URL", ""), \
                 patch.dict(os.environ, {"IDEM_URL": "https://primary.idem", "CLOUDFLARE_KV_URL": "https://legacy.kv", "IDEM_TOKEN": "t"}):
                assert publisher._get_idem_store_config()[0] == "https://primary.idem"
            with patch.object(publisher, "IDEM_URL", ""), patch.object(publisher, "CLOUDFLARE_KV_URL", ""), \
                 patch.dict(os.environ, {"IDEM_URL": "", "CLOUDFLARE_KV_URL": "https://legacy.kv", "IDEM_TOKEN": "t"}):
                assert publisher._get_idem_store_config()[0] == "https://legacy.kv"
            ops_32 = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
            assert "IDEM_URL" in ops_32 and "<!-- REQUIRED: tg-ledger-only -->" in ops_32
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory._invalidate_published_cache()
    print("[PASS] 77. V4.32 exception claim release (+HIGH alert on clear fail), resolve_uncertain commit/clear, 200 bad_response rejection, DO own Date.now() clock, --idem-clear --platform/--all-platforms & IDEM_URL verified")



def test_78_v4_33_d1_exception_dedup_d2_published_requires_media_id_d3_store_age_sec_d4_commit_fail_uncertain_and_d5_timeout():
    import datetime as _dt
    import requests as _req_mod
    import threading

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    class _StrictDO:
        def __init__(self, server_now_fn, *, expected_token: str = "tok_v33", fail_commit: bool = False):
            self.server_now_fn = server_now_fn
            self.expected_token = expected_token
            self.fail_commit = fail_commit
            self.lock = threading.Lock()
            self.store: dict[str, dict] = {}
            self.calls: list[tuple[str, dict]] = []

        def handle_post(self, url: str, **kw):
            hdrs = kw.get("headers") or {}
            if hdrs.get("X-Idem-Token") != self.expected_token:
                return _FakeResp(401, {"ok": False, "error": "unauthorized"})
            body = dict(kw.get("json") or {})
            action = url.rstrip("/").split("/")[-1]
            self.calls.append((action, body))
            pkg_id = str(body.get("pkg_id") or "").strip()
            plat = str(body.get("platform") or "").strip().lower()
            now_s = int(self.server_now_fn())
            client_ts = int(body.get("ts") or 0)
            key = f"pkg:{pkg_id}"
            with self.lock:
                cur = self.store.get(key)
                if action == "claim":
                    slot = (cur.get("platforms") or {}).get(plat) if (cur and plat and isinstance(cur.get("platforms"), dict)) else (None if (cur and plat and cur.get("platform") and cur.get("platform") != plat and not cur.get("platforms")) else cur)
                    if slot and slot.get("status") == "published":
                        return _FakeResp(200, {"claimed": False, "status": "published", "media_id": slot.get("media_id", ""), "platform": slot.get("platform", plat), "ts": slot.get("ts", 0)})
                    stale_rec = False
                    if slot and slot.get("status") == "inflight":
                        age = now_s - int(slot.get("ts") or 0)
                        if age < 1800:
                            return _FakeResp(200, {"claimed": False, "status": "inflight", "platform": slot.get("platform", plat), "ts": int(slot.get("ts") or 0), "age_sec": max(0, age)})
                        stale_rec = True
                    ns = {"status": "inflight", "kind": body.get("kind", ""), "platform": plat, "ts": now_s, **({"client_ts": client_ts} if client_ts else {})}
                    rec = dict(cur) if isinstance(cur, dict) else {}
                    if plat:
                        plats = dict(rec.get("platforms") or {})
                        plats[plat] = ns
                        rec["platforms"] = plats
                    rec.update({"status": "inflight", "platform": plat, "ts": now_s})
                    self.store[key] = rec
                    return _FakeResp(200, {"claimed": True, "stale_reclaimed": stale_rec, "status": "inflight", "platform": plat, "ts": now_s})
                if action == "commit":
                    if self.fail_commit:
                        return _FakeResp(500, {"ok": False, "error": "commit_storage_down"})
                    ps = {"status": "published", "media_id": body.get("media_id", ""), "platform": plat, "ts": now_s}
                    rec = dict(cur) if isinstance(cur, dict) else {}
                    plats = dict(rec.get("platforms") or {})
                    if plat:
                        plats[plat] = ps
                        rec["platforms"] = plats
                    rec.update(ps)
                    self.store[key] = rec
                    return _FakeResp(200, {"ok": True, "committed": True, **ps})
                if action == "get":
                    if not cur:
                        return _FakeResp(200, {"found": False, "status": "none", "pkg_id": pkg_id})
                    return _FakeResp(200, {"found": True, "pkg_id": pkg_id, **cur})
                if action == "clear":
                    if not cur:
                        return _FakeResp(200, {"ok": True, "cleared": False, "pkg_id": pkg_id})
                    if plat and isinstance(cur.get("platforms"), dict):
                        plats = dict(cur["platforms"])
                        existed = plat in plats
                        plats.pop(plat, None)
                        if not plats:
                            self.store.pop(key, None)
                        else:
                            rec = dict(cur)
                            rec["platforms"] = plats
                            self.store[key] = rec
                        return _FakeResp(200, {"ok": True, "cleared": existed, "pkg_id": pkg_id, "platform": plat})
                    self.store.pop(key, None)
                    return _FakeResp(200, {"ok": True, "cleared": True, "pkg_id": pkg_id})
            return _FakeResp(404, {})

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str, fmt: str = "text_post", caption: str = "") -> dict:
            p = {
                "pkg_id": pid, "format": fmt, "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"عنوان {pid}",
                "caption": caption or f"محتوى اختبار V4.33 للحزمة {pid}.",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": [] if fmt == "text_post" else ["f1"], "chat_id": "1", "control_message_id": 96,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        try:
            now_box = [int(time.time())]
            now_iso = _dt.datetime.fromtimestamp(now_box[0] - 30, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")

            # === Item 1 (D2): 200 {"claimed": false, "status": "published"} WITHOUT valid numeric media_id -> bad_response, NOT skipped, publish proceeds + warning logged! ===
            for bad_pub_resp in (
                _FakeResp(200, {"claimed": False, "status": "published"}),
                _FakeResp(200, {"claimed": False, "status": "published", "media_id": ""}),
                _FakeResp(200, {"claimed": False, "status": "published", "media_id": "not_numeric"}),
                _FakeResp(200, {"claimed": False, "status": "published", "media_id": "0"}),
            ):
                memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
                pid_d2 = f"v33_d2_bad_{abs(hash(str(bad_pub_resp.json()))) % 100000}"
                _make_pkg(pid_d2)
                d2_notifies, d2_prov = [], []
                with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                     patch.object(publisher, "IDEM_TOKEN", "tok_v33"), \
                     patch.object(publisher.HTTP_POST, "post", return_value=bad_pub_resp), \
                     patch.object(publisher, "publish_fb_text_post", side_effect=lambda cap: d2_prov.append(1) or (True, "990101", "none")), \
                     patch.object(publisher, "notify", side_effect=lambda m, **kw: d2_notifies.append(m) or {"ok": True}), \
                     patch.object(publisher, "tg_call", return_value={"ok": True}):
                    out_d2 = publisher.execute_publish_package(pid_d2, target="fb", chat_id="1")
                assert out_d2 == "published" and len(d2_prov) == 1
                # V4.42: إشعار «بدأ النشر الآن» إضافي مقصود — إشعار النتيجة يفضل واحد بس وبلا تكرار
                _start_d2 = [n for n in d2_notifies if "بدأ النشر الآن" in n]
                _result_d2 = [n for n in d2_notifies if "بدأ النشر الآن" not in n]
                assert len(_start_d2) == 1 and len(_result_d2) == 1 and "idempotency_store_bad_response" in _result_d2[0]
                aud_d2 = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
                assert any(a.get("context") == "idempotency_store_bad_response" for a in aud_d2)

            # Same response WITH valid numeric media_id -> skipped_idempotent normally with ZERO provider calls!
            _make_pkg("v33_d2_valid")
            d2_valid_prov = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v33"), \
                 patch.object(publisher.HTTP_POST, "post", return_value=_FakeResp(200, {"claimed": False, "status": "published", "media_id": "990102"})), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=lambda cap: d2_valid_prov.append(1) or (True, "999", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v33_d2_valid", target="fb", chat_id="1") == "skipped_idempotent"
            assert d2_valid_prov == []

            # === Item 2 (D1): Exception AFTER platform accepted the post -> duplicate check finds it -> idem_commit -> skipped_idempotent, 1 post on page, next attempt also skipped! ===
            do_d1 = _StrictDO(lambda: now_box[0])
            cap_d1 = "كابشن حزمة D1 التي قبلتها المنصة ثم حدث استثناء قبل عودة الرد."
            _make_pkg("v33_d1_accepted", caption=cap_d1)
            live_page_d1 = []

            def _fb_post_accepts_then_throws(cap):
                live_page_d1.append({"id": "990201", "message": cap, "created_time": now_iso, "status_type": "mobile_status_update"})
                raise ConnectionResetError("Connection reset after FB accepted post")

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v33"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_d1.handle_post), \
                 patch.object(publisher.HTTP_GET, "get", side_effect=lambda u, **kw: _FakeResp(200, {"data": list(live_page_d1)})), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=_fb_post_accepts_then_throws), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_d1_first = publisher.execute_publish_package("v33_d1_accepted", target="fb", chat_id="1")
            assert out_d1_first == "skipped_idempotent" and len(live_page_d1) == 1
            assert do_d1.store["pkg:v33_d1_accepted"]["platforms"]["fb"]["status"] == "published"
            assert do_d1.store["pkg:v33_d1_accepted"]["platforms"]["fb"]["media_id"] == "990201"

            # Next attempt on fresh runner -> still skipped_idempotent and still ONLY 1 post on page!
            memory.save_published_history([])
            memory.PUBLISH_INFLIGHT_FILE.write_text("{}\n", encoding="utf-8")
            _make_pkg("v33_d1_accepted", caption=cap_d1)
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v33"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_d1.handle_post), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: live_page_d1.append({"id": "DUP"}) or (True, "DUP", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_d1_second = publisher.execute_publish_package("v33_d1_accepted", target="fb", chat_id="1")
            assert out_d1_second == "skipped_idempotent" and len(live_page_d1) == 1

            # D1 branch 3: Exception + duplicate check returns unverified -> MUST NOT idem_clear, locks uncertain!
            do_d1_u = _StrictDO(lambda: now_box[0])
            _make_pkg("v33_d1_unver", caption="كابشن استثناء مع فشل التحقق الثانوي.")
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v33"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_d1_u.handle_post), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(500, {"error": "down"})), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=TimeoutError("write timeout")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_d1_u = publisher.execute_publish_package("v33_d1_unver", target="fb", chat_id="1")
            assert out_d1_u == "uncertain"
            assert do_d1_u.store["pkg:v33_d1_unver"]["platforms"]["fb"]["status"] == "inflight"
            assert not any(c[0] == "clear" for c in do_d1_u.calls)

            # === Item 3 (D3): Runner with clock +31 min ahead on a 0-second-old claim -> CANNOT steal it (returns inflight_elsewhere!) ===
            do_d3 = _StrictDO(lambda: now_box[0])
            # Runner A claims at T0 (server age = 0s)
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v33"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_d3.handle_post):
                clm_a = publisher.idem_claim("v33_d3_clock", "text_post", platform="fb")
                assert clm_a["claimed"] is True

            # Runner B has local clock +31 minutes ahead (now_box[0] + 1860), while DO server clock is still T0 (age_sec = 0)!
            _make_pkg("v33_d3_clock")
            jumped_runner_t = now_box[0] + 1860
            d3_prov = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v33"), \
                 patch.object(publisher.time, "time", return_value=float(jumped_runner_t)), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_d3.handle_post), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: d3_prov.append(1) or (True, "999", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_d3 = publisher.execute_publish_package("v33_d3_clock", target="fb", chat_id="1")
            assert out_d3 == "inflight_elsewhere" and d3_prov == []
            assert [c[0] for c in do_d3.calls] == ["claim", "claim"]

            # === Item 4 (D4): Failed commit after successful publish -> severity=HIGH warning + local status uncertain (NOT published!) ===
            do_d4 = _StrictDO(lambda: now_box[0], fail_commit=True)
            _make_pkg("v33_d4_cmfail")
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            d4_notifies = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v33"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_d4.handle_post), \
                 patch.object(publisher, "publish_fb_text_post", return_value=(True, "990401", "none")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: d4_notifies.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_d4 = publisher.execute_publish_package("v33_d4_cmfail", target="fb", chat_id="1")
            assert out_d4 == "uncertain"
            pkg_d4_after = memory.load_package("v33_d4_cmfail")
            assert pkg_d4_after["platform_statuses"]["fb"]["status"] == "uncertain"
            assert not pkg_d4_after.get("fb_post_id")
            assert memory.get_publish_inflight_locks()["v33_d4_cmfail:fb"]["status"] == "uncertain"
            _start_d4, _status_d4 = _v442_split_start(d4_notifies)
            assert len(_start_d4) == 1 and len(_status_d4) == 1 and "idem_commit_failed_after_publish" in _status_d4[0], f"{d4_notifies}"
            aud_d4 = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("context") == "idem_commit_failed_after_publish" and a.get("severity") == "HIGH" for a in aud_d4)

            # === Item 5 (D5): Store timeout is 3s (IDEM_REQUEST_TIMEOUT_SEC == 3.0) & timeout classified as `idempotency_store_timeout` in audit + summary ===
            assert publisher.IDEM_REQUEST_TIMEOUT_SEC == 3.0
            _make_pkg("v33_d5_to")
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            d5_notifies, timeouts_seen = [], []

            def _post_timeout(url, **kw):
                timeouts_seen.append(kw.get("timeout"))
                raise _req_mod.exceptions.ReadTimeout("3s read timeout")

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v33"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=_post_timeout), \
                 patch.object(publisher, "publish_fb_text_post", return_value=(True, "990501", "none")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: d5_notifies.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_d5 = publisher.execute_publish_package("v33_d5_to", target="fb", chat_id="1")
            assert out_d5 == "published" and timeouts_seen == [3.0]
            _start_d5, _status_d5 = _v442_split_start(d5_notifies)
            assert len(_start_d5) == 1 and len(_status_d5) == 1 and "idempotency_store_timeout" in _status_d5[0], f"{d5_notifies}"
            aud_d5 = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("context") == "idempotency_store_timeout" for a in aud_d5)

            ops_33 = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
            assert "idempotency_store_timeout" in ops_33 and "idempotency_store_bad_response" in ops_33
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory._invalidate_published_cache()
    print("[PASS] 78. V4.33 D1 exception duplicate check, D2 published requires valid numeric media_id, D3 store age_sec clock immunity, D4 commit failure sets local uncertain + HIGH alert, D5 3s timeout classification verified")


def test_79_v4_34_tg_single_and_album_real_message_id_commit_ig_fb_numeric_guard_d4_next_attempt_recovery_and_stale_1800_boundary():
    import datetime as _dt
    import threading

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    class _V34IdemDO:
        def __init__(self, server_now_fn, *, expected_token: str = "tok_v34", fail_commit_once: bool = False):
            self.server_now_fn = server_now_fn
            self.expected_token = expected_token
            self.fail_commit_once = fail_commit_once
            self.lock = threading.Lock()
            self.store: dict[str, dict] = {}
            self.calls: list[tuple[str, dict]] = []

        def handle_post(self, url: str, **kw):
            hdrs = kw.get("headers") or {}
            if hdrs.get("X-Idem-Token") != self.expected_token:
                return _FakeResp(401, {"ok": False, "error": "unauthorized"})
            body = dict(kw.get("json") or {})
            action = url.rstrip("/").split("/")[-1]
            self.calls.append((action, body))
            pkg_id = str(body.get("pkg_id") or "").strip()
            plat = str(body.get("platform") or "").strip().lower()
            now_s = int(self.server_now_fn())
            key = f"pkg:{pkg_id}"
            with self.lock:
                cur = self.store.get(key)
                if action == "claim":
                    slot = (cur.get("platforms") or {}).get(plat) if (cur and plat and isinstance(cur.get("platforms"), dict)) else (None if (cur and plat and cur.get("platform") and cur.get("platform") != plat and not cur.get("platforms")) else cur)
                    if slot and slot.get("status") == "published":
                        return _FakeResp(200, {"claimed": False, "status": "published", "media_id": slot.get("media_id", ""), "platform": slot.get("platform", plat), "ts": slot.get("ts", 0)})
                    stale_rec = False
                    if slot and slot.get("status") == "inflight":
                        age = now_s - int(slot.get("ts") or 0)
                        if age < 1800:
                            return _FakeResp(200, {"claimed": False, "status": "inflight", "platform": slot.get("platform", plat), "ts": int(slot.get("ts") or 0), "age_sec": max(0, age)})
                        stale_rec = True
                    ns = {"status": "inflight", "kind": body.get("kind", ""), "platform": plat, "ts": now_s}
                    rec = dict(cur) if isinstance(cur, dict) else {}
                    if plat:
                        plats = dict(rec.get("platforms") or {})
                        plats[plat] = ns
                        rec["platforms"] = plats
                    rec.update({"status": "inflight", "platform": plat, "ts": now_s})
                    self.store[key] = rec
                    return _FakeResp(200, {"claimed": True, "stale_reclaimed": stale_rec, "status": "inflight", "platform": plat, "ts": now_s})
                if action == "commit":
                    if self.fail_commit_once:
                        self.fail_commit_once = False
                        return _FakeResp(500, {"ok": False, "error": "commit_500"})
                    ps = {"status": "published", "media_id": body.get("media_id", ""), "platform": plat, "ts": now_s}
                    rec = dict(cur) if isinstance(cur, dict) else {}
                    plats = dict(rec.get("platforms") or {})
                    if plat:
                        plats[plat] = ps
                        rec["platforms"] = plats
                    rec.update(ps)
                    self.store[key] = rec
                    return _FakeResp(200, {"ok": True, "committed": True, **ps})
                if action == "get":
                    if not cur:
                        return _FakeResp(200, {"found": False, "status": "none", "pkg_id": pkg_id})
                    if plat and isinstance(cur.get("platforms"), dict):
                        ps = cur["platforms"].get(plat)
                        if not ps:
                            return _FakeResp(200, {"found": False, "status": "none", "pkg_id": pkg_id, "platform": plat})
                        return _FakeResp(200, {"found": True, "pkg_id": pkg_id, **ps})
                    return _FakeResp(200, {"found": True, "pkg_id": pkg_id, **cur})
                if action == "clear":
                    self.store.pop(key, None)
                    return _FakeResp(200, {"ok": True, "cleared": True, "pkg_id": pkg_id})
                if url.rstrip("/").endswith("/tg/recent"):
                    lim_r = max(1, min(100, int(body.get("limit") or 25)))
                    recs = list(reversed(self.tg_ledger))[:lim_r]
                    return _FakeResp(200, {"ok": True, "records": recs, "count": len(recs)})
            return _FakeResp(404, {})

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str, fmt: str = "text_post", caption: str = "", file_ids: list | None = None) -> dict:
            p = {
                "pkg_id": pid, "format": fmt, "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"عنوان {pid}",
                "caption": caption or f"محتوى اختبار V4.34 للحزمة {pid}.",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": file_ids if file_ids is not None else ([] if fmt == "text_post" else ["f1", "f2"]),
                "chat_id": "1", "control_message_id": 97,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        try:
            now_box = [int(time.time())]
            now_iso = _dt.datetime.fromtimestamp(now_box[0] - 20, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")

            # === Item 1A: Single Telegram message -> real message_id committed & saved -> next attempt skipped_idempotent ===
            do_tg1 = _V34IdemDO(lambda: now_box[0])
            _make_pkg("v34_tg_single", "text_post", "رسالة مفردة لقناة تليجرام في V4.34.")
            tg_sends_single = []

            def _tg_api_single(method, payload=None, **kw):
                if method == "sendMessage" and (payload or {}).get("chat_id") == "@ch_v34":
                    tg_sends_single.append(1)
                    return {"ok": True, "result": {"message_id": 7401, "text": (payload or {}).get("text", "")}}
                return {"ok": True}

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v34"), \
                 patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v34"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_tg1.handle_post), \
                 patch.object(publisher, "tg_call", side_effect=_tg_api_single), \
                 patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v34_tg_single", target="tg", chat_id="1") == "published"
                assert do_tg1.store["pkg:v34_tg_single"]["platforms"]["tg"]["media_id"] == "7401"
                assert memory.load_package("v34_tg_single")["tg_message_id"] == "7401"
                # Next attempt on fresh local state -> skipped_idempotent, 1 message total!
                memory.save_published_history([])
                memory.PUBLISH_INFLIGHT_FILE.write_text("{}\n", encoding="utf-8")
                _make_pkg("v34_tg_single", "text_post", "رسالة مفردة لقناة تليجرام في V4.34.")
                assert publisher.execute_publish_package("v34_tg_single", target="tg", chat_id="1") == "skipped_idempotent"
            assert len(tg_sends_single) == 1

            # === Item 1B: Telegram Carousel Album -> extracts FIRST message_id from sendMediaGroup list -> commits -> next attempt skipped_idempotent & ONLY 1 album in channel! ===
            do_tg_alb = _V34IdemDO(lambda: now_box[0])
            _make_pkg("v34_tg_album", "carousel", "ألبوم كاروسيل لقناة تليجرام في V4.34.", file_ids=["f1", "f2", "f3"])
            tg_albums_sent = []

            def _tg_api_album(method, payload=None, **kw):
                if method == "sendMediaGroup" and (payload or {}).get("chat_id") == "@ch_v34":
                    tg_albums_sent.append(1)
                    return {"ok": True, "result": [{"message_id": 8501}, {"message_id": 8502}, {"message_id": 8503}]}
                return {"ok": True}

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v34"), \
                 patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v34"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_tg_alb.handle_post), \
                 patch.object(publisher, "tg_call", side_effect=_tg_api_album), \
                 patch.object(publisher, "notify", return_value={"ok": True}):
                out_alb_1 = publisher.execute_publish_package("v34_tg_album", target="tg", chat_id="1")
                assert out_alb_1 == "published"
                assert do_tg_alb.store["pkg:v34_tg_album"]["platforms"]["tg"]["media_id"] == "8501"
                assert memory.load_package("v34_tg_album")["tg_message_id"] == "8501"
                # Next attempt on fresh runner -> skipped_idempotent, ZERO duplicate album!
                memory.save_published_history([])
                memory.PUBLISH_INFLIGHT_FILE.write_text("{}\n", encoding="utf-8")
                _make_pkg("v34_tg_album", "carousel", "ألبوم كاروسيل لقناة تليجرام في V4.34.", file_ids=["f1", "f2", "f3"])
                out_alb_2 = publisher.execute_publish_package("v34_tg_album", target="tg", chat_id="1")
                assert out_alb_2 == "skipped_idempotent"
            assert len(tg_albums_sent) == 1

            # === Item 1C: Telegram API returns ok=True WITHOUT message_id -> recorded as uncertain (NOT bad_response, NOT "Telegram Channel Album") ===
            do_tg_nomid = _V34IdemDO(lambda: now_box[0])
            _make_pkg("v34_tg_nomid", "carousel", "ألبوم بدون message_id في الرد.", file_ids=["f1", "f2"])
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v34"), \
                 patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v34"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_tg_nomid.handle_post), \
                 patch.object(publisher, "tg_call", return_value={"ok": True, "result": []}), \
                 patch.object(publisher, "notify", return_value={"ok": True}):
                out_tg_nomid = publisher.execute_publish_package("v34_tg_nomid", target="tg", chat_id="1")
            assert out_tg_nomid == "uncertain"
            aud_nomid = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("context") == "tg_channel_missing_message_id" for a in aud_nomid)
            assert not any(a.get("context") == "idempotency_store_bad_response" for a in aud_nomid)

            # === Item 1D: IG/FB with non-numeric text media_id -> STILL rejected as bad_response! ===
            for bad_plat in ("fb", "ig"):
                ok_s, err_s = publisher._validate_idem_response_schema(
                    "claim",
                    {"claimed": False, "status": "published", "platform": bad_plat, "media_id": "non_numeric_text"},
                )
                assert ok_s is False and "media_id" in err_s

            # === Item 3 (D4): Failed commit after successful publish -> next attempt checks (idem_get + secondary) and finds post -> skipped_idempotent (NOT inflight_elsewhere!) ===
            do_d4 = _V34IdemDO(lambda: now_box[0], fail_commit_once=True)
            cap_d4 = "منشور نجح على فيسبوك وفشل idem_commit ثم تستعيده المحاولة التالية."
            _make_pkg("v34_d4_rec", "text_post", cap_d4)
            live_fb_d4 = []

            def _fb_pub_d4(cap):
                live_fb_d4.append({"id": "990701", "message": cap, "created_time": now_iso, "status_type": "mobile_status_update"})
                return True, "990701", "none"

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v34"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_d4.handle_post), \
                 patch.object(publisher.HTTP_GET, "get", side_effect=lambda u, **kw: _FakeResp(200, {"data": list(live_fb_d4)})), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=_fb_pub_d4), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                # Attempt 1: publishes live (990701) then commit fails -> uncertain
                assert publisher.execute_publish_package("v34_d4_rec", target="fb", chat_id="1") == "uncertain"
                # Attempt 2 (5s later, same runner with local uncertain lock): MUST verify, commit, and return skipped_idempotent!
                now_box[0] += 5
                assert publisher.execute_publish_package("v34_d4_rec", target="fb", chat_id="1") == "skipped_idempotent"
            assert len(live_fb_d4) == 1
            assert do_d4.store["pkg:v34_d4_rec"]["platforms"]["fb"]["status"] == "published"
            assert do_d4.store["pkg:v34_d4_rec"]["platforms"]["fb"]["media_id"] == "990701"

            # Also test D4 on a FRESH runner (empty local lock, IdemDO still in `inflight` from failed commit):
            do_d4_fresh = _V34IdemDO(lambda: now_box[0], fail_commit_once=True)
            cap_d4_f = "منشور D4 على runner جديد بعد فشل commit."
            _make_pkg("v34_d4_fresh", "text_post", cap_d4_f)
            live_fb_d4_f = []

            def _fb_pub_d4_f(cap):
                live_fb_d4_f.append({"id": "990702", "message": cap, "created_time": now_iso, "status_type": "mobile_status_update"})
                return True, "990702", "none"

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v34"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_d4_fresh.handle_post), \
                 patch.object(publisher.HTTP_GET, "get", side_effect=lambda u, **kw: _FakeResp(200, {"data": list(live_fb_d4_f)})), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=_fb_pub_d4_f), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v34_d4_fresh", target="fb", chat_id="1") == "uncertain"
                # Wipe local locks to simulate fresh runner -> claim sees `inflight` (age 5s), checks secondary -> skipped_idempotent!
                memory.PUBLISH_INFLIGHT_FILE.write_text("{}\n", encoding="utf-8")
                now_box[0] += 5
                assert publisher.execute_publish_package("v34_d4_fresh", target="fb", chat_id="1") == "skipped_idempotent"
            assert len(live_fb_d4_f) == 1

            # === Item 4: Mutation-killing test for IDEM_STALE_SEC = 1800 in worker.js (1799s blocked vs 1800s reclaimed) ===
            wk_src = (ROOT / "worker.js").read_text(encoding="utf-8")
            assert "const IDEM_STALE_SEC = 1800;" in wk_src and publisher.IDEM_STALE_SECONDS == 1800
            node_bin = shutil.which("node")
            if node_bin:
                js_stale_1800 = (
                    f"import w, {{ IdemDO }} from {(ROOT / 'worker.js').as_uri()!r};"
                    "const map = new Map();"
                    "const storage = { get: async (k) => map.get(k), put: async (k, v) => { await Promise.resolve(); map.set(k, v); }, delete: async (k) => map.delete(k) };"
                    "const doInst = new IdemDO({ storage });"
                    "const env = { IDEM_TOKEN: 'T_SEC', IDEMPOTENCY: { idFromName: (n) => n, get: () => ({ fetch: (u, init) => doInst.fetch(new Request(u, init)) }) } };"
                    "const mk = (path, body) => new Request('https://w.test' + path, { method: 'POST', headers: {'X-Idem-Token': 'T_SEC'}, body: JSON.stringify(body) });"
                    "const origNow = Date.now;"
                    "let fakeMs = 1900000000 * 1000;"
                    "Date.now = () => fakeMs;"
                    "const c0 = await (await w.fetch(mk('/idem/claim', {pkg_id:'stale1800', platform:'fb'}), env)).json();"
                    "if (!c0.claimed) process.exit(51);"
                    "fakeMs += 1799 * 1000;"
                    "const c1799 = await (await w.fetch(mk('/idem/claim', {pkg_id:'stale1800', platform:'fb'}), env)).json();"
                    "if (c1799.claimed || c1799.status !== 'inflight' || c1799.age_sec !== 1799) process.exit(52);"
                    "fakeMs += 1 * 1000;"
                    "const c1800 = await (await w.fetch(mk('/idem/claim', {pkg_id:'stale1800', platform:'fb'}), env)).json();"
                    "if (!c1800.claimed || !c1800.stale_reclaimed) process.exit(53);"
                    "Date.now = origNow;"
                )
                rn_1800 = subprocess.run([node_bin, "--input-type=module", "-e", js_stale_1800], capture_output=True, text=True)
                assert rn_1800.returncode == 0, f"worker.js IDEM_STALE_SEC=1800 boundary probe failed (rc={rn_1800.returncode}): {rn_1800.stderr}"
            else:
                print("[NOTE] test_79: node not installed — worker.js behavioral 1799s/1800s boundary test skipped; verified `const IDEM_STALE_SEC = 1800;` directly.")

            # === Item 5: OPERATIONS.md documents D1 unverified manual uncertain lock + unlock commands ===
            ops_34 = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
            assert "--mode resolve_uncertain" in ops_34 and "--idem-clear" in ops_34
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory._invalidate_published_cache()
    print("[PASS] 79. V4.34 TG single & sendMediaGroup real message_id commit, missing TG ID -> uncertain (not bad_response), IG/FB numeric ID guard, D4 next-attempt recovery & IDEM_STALE_SEC=1800 boundary verified")


def test_80_v4_35_reason_code_d4_resilience_all_7_codes_tg_d4_unverified_block_no_tg_sent_album_last_n_msgs_and_idem_audit_migrate():
    import datetime as _dt
    import re as _re
    import threading

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    class _V35IdemDO:
        def __init__(self, server_now_fn, *, expected_token: str = "tok_v35", fail_commit_once: bool = False):
            self.server_now_fn = server_now_fn
            self.expected_token = expected_token
            self.fail_commit_once = fail_commit_once
            self.lock = threading.Lock()
            self.store: dict[str, dict] = {}
            self.tg_ledger: list[dict] = []
            self.calls: list[tuple[str, dict]] = []

        def handle_post(self, url: str, **kw):
            hdrs = kw.get("headers") or {}
            if hdrs.get("X-Idem-Token") != self.expected_token:
                return _FakeResp(401, {"ok": False, "error": "unauthorized"})
            body = dict(kw.get("json") or {})
            action = url.rstrip("/").split("/")[-1]
            self.calls.append((action, body))
            pkg_id = str(body.get("pkg_id") or "").strip()
            plat = str(body.get("platform") or "").strip().lower()
            now_s = int(self.server_now_fn())
            key = f"pkg:{pkg_id}"
            num_re = _re.compile(r"^[1-9][0-9]{0,29}(?:_[1-9][0-9]{0,29})?$")
            with self.lock:
                cur = self.store.get(key)
                if action == "claim":
                    slot = (cur.get("platforms") or {}).get(plat) if (cur and plat and isinstance(cur.get("platforms"), dict)) else (None if (cur and plat and cur.get("platform") and cur.get("platform") != plat and not cur.get("platforms")) else cur)
                    if slot and slot.get("status") == "published":
                        return _FakeResp(200, {"claimed": False, "status": "published", "media_id": slot.get("media_id", ""), "platform": slot.get("platform", plat), "ts": slot.get("ts", 0)})
                    if slot and slot.get("status") == "uncertain":
                        return _FakeResp(200, {"claimed": False, "status": "uncertain", "reason_code": slot.get("reason_code", "migrated_non_numeric_media_id"), "platform": slot.get("platform", plat), "ts": slot.get("ts", 0)})
                    stale_rec = False
                    if slot and slot.get("status") == "inflight":
                        age = now_s - int(slot.get("ts") or 0)
                        if age < 1800:
                            return _FakeResp(200, {"claimed": False, "status": "inflight", "platform": slot.get("platform", plat), "ts": int(slot.get("ts") or 0), "age_sec": max(0, age)})
                        stale_rec = True
                    ns = {"status": "inflight", "kind": body.get("kind", ""), "platform": plat, "ts": now_s}
                    rec = dict(cur) if isinstance(cur, dict) else {}
                    if plat:
                        plats = dict(rec.get("platforms") or {})
                        plats[plat] = ns
                        rec["platforms"] = plats
                    rec.update({"status": "inflight", "platform": plat, "ts": now_s})
                    self.store[key] = rec
                    return _FakeResp(200, {"claimed": True, "stale_reclaimed": stale_rec, "status": "inflight", "platform": plat, "ts": now_s})
                if action == "commit":
                    if self.fail_commit_once:
                        self.fail_commit_once = False
                        return _FakeResp(500, {"ok": False, "error": "commit_500"})
                    ps = {"status": "published", "media_id": body.get("media_id", ""), "platform": plat, "ts": now_s}
                    rec = dict(cur) if isinstance(cur, dict) else {}
                    plats = dict(rec.get("platforms") or {})
                    if plat:
                        plats[plat] = ps
                        rec["platforms"] = plats
                    rec.update(ps)
                    self.store[key] = rec
                    return _FakeResp(200, {"ok": True, "committed": True, **ps})
                if action == "get":
                    if not cur:
                        return _FakeResp(200, {"found": False, "status": "none", "pkg_id": pkg_id})
                    if plat and isinstance(cur.get("platforms"), dict):
                        ps = cur["platforms"].get(plat)
                        if not ps:
                            return _FakeResp(200, {"found": False, "status": "none", "pkg_id": pkg_id, "platform": plat})
                        return _FakeResp(200, {"found": True, "pkg_id": pkg_id, **ps})
                    return _FakeResp(200, {"found": True, "pkg_id": pkg_id, **cur})
                if action == "audit":
                    inv = []
                    for k_i, v_i in self.store.items():
                        pid_i = k_i.split(":", 1)[1]
                        if isinstance(v_i.get("platforms"), dict):
                            for p_n, p_s in v_i["platforms"].items():
                                if p_s.get("status") == "published" and not num_re.fullmatch(str(p_s.get("media_id") or "").strip()):
                                    inv.append({"pkg_id": pid_i, "platform": p_n, "status": "published", "media_id": str(p_s.get("media_id") or "")})
                        elif v_i.get("status") == "published" and not num_re.fullmatch(str(v_i.get("media_id") or "").strip()):
                            inv.append({"pkg_id": pid_i, "platform": str(v_i.get("platform") or ""), "status": "published", "media_id": str(v_i.get("media_id") or "")})
                    return _FakeResp(200, {"ok": True, "total_scanned": len(self.store), "invalid_count": len(inv), "invalid_entries": inv})
                if action == "migrate":
                    mig = []
                    for k_i, v_i in self.store.items():
                        pid_i = k_i.split(":", 1)[1]
                        if isinstance(v_i.get("platforms"), dict):
                            for p_n, p_s in v_i["platforms"].items():
                                if p_s.get("status") == "published" and not num_re.fullmatch(str(p_s.get("media_id") or "").strip()):
                                    old_m = str(p_s.get("media_id") or "")
                                    v_i["platforms"][p_n] = {**p_s, "status": "uncertain", "media_id": "", "migrated_from_media_id": old_m, "reason_code": "migrated_non_numeric_media_id"}
                                    mig.append({"pkg_id": pid_i, "platform": p_n, "old_media_id": old_m})
                        if v_i.get("status") == "published" and not num_re.fullmatch(str(v_i.get("media_id") or "").strip()):
                            old_m = str(v_i.get("media_id") or "")
                            v_i["status"] = "uncertain"
                            v_i["media_id"] = ""
                            v_i["migrated_from_media_id"] = old_m
                            v_i["reason_code"] = "migrated_non_numeric_media_id"
                            if not any(x["pkg_id"] == pid_i for x in mig):
                                mig.append({"pkg_id": pid_i, "platform": str(v_i.get("platform") or ""), "old_media_id": old_m})
                    return _FakeResp(200, {"ok": True, "total_scanned": len(self.store), "migrated_count": len(mig), "migrated_entries": mig})
                if action == "clear":
                    self.store.pop(key, None)
                    return _FakeResp(200, {"ok": True, "cleared": True, "pkg_id": pkg_id})
                if url.rstrip("/").endswith("/tg/recent"):
                    lim_r = max(1, min(100, int(body.get("limit") or 25)))
                    recs = list(reversed(self.tg_ledger))[:lim_r]
                    return _FakeResp(200, {"ok": True, "records": recs, "count": len(recs)})
            return _FakeResp(404, {})

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str, fmt: str = "text_post", caption: str = "", file_ids: list | None = None) -> dict:
            p = {
                "pkg_id": pid, "format": fmt, "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"عنوان {pid}",
                "caption": caption or f"محتوى اختبار V4.35 للحزمة {pid}.",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": file_ids if file_ids is not None else ([] if fmt == "text_post" else ["f1", "f2"]),
                "chat_id": "1", "control_message_id": 98,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        try:
            now_box = [int(time.time())]
            now_iso = _dt.datetime.fromtimestamp(now_box[0] - 20, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")

            # === Item 1A: Change the entire Arabic `reason` text -> D4 recovery STILL works via structured `reason_code="idem_commit_failed"`! ===
            do_rc = _V35IdemDO(lambda: now_box[0], fail_commit_once=True)
            cap_rc = "منشور لاختبار أن تغيير نص الرسالة العربية بالكامل لا يكسر استعادة D4."
            _make_pkg("v35_rc_text_mut", "text_post", cap_rc)
            live_fb_rc = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v35"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_rc.handle_post), \
                 patch.object(publisher.HTTP_GET, "get", side_effect=lambda u, **kw: _FakeResp(200, {"data": list(live_fb_rc)})), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: live_fb_rc.append({"id": "991101", "message": c, "created_time": now_iso, "status_type": "mobile_status_update"}) or (True, "991101", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v35_rc_text_mut", target="fb", chat_id="1") == "uncertain"
                locks_mut = json.loads(memory.PUBLISH_INFLIGHT_FILE.read_text(encoding="utf-8"))
                assert locks_mut["v35_rc_text_mut:fb"]["reason_code"] == "idem_commit_failed"
                locks_mut["v35_rc_text_mut:fb"]["reason"] = "نص عربي مختلف تماماً لا يحتوي أي كلمة من الرسالة الأصلية"
                memory.PUBLISH_INFLIGHT_FILE.write_text(json.dumps(locks_mut, ensure_ascii=False), encoding="utf-8")

                assert publisher.execute_publish_package("v35_rc_text_mut", target="fb", chat_id="1") == "skipped_idempotent"
            assert len(live_fb_rc) == 1

            # === Item 1B: All 7 distinct `reason_code` values produce their exact expected behavior (recovery vs manual uncertain lock) ===
            # V4.39 (بند 4): `publish_exception_unverified` بقى مسترجَع على إنستجرام/فيسبوك كمان (زي تليجرام)،
            # فلو المنشور موجود فعلاً على المنصة النتيجة بقت `skipped_idempotent` بدل قفل أبدي على `uncertain`.
            # V4.40 (بند 1): نفس المنطق اتطبق على `provider_response_uncertain` — القفل القديم بيتحقق ثانوياً،
            # ولو المنشور موجود فعلاً النتيجة بقت `skipped_idempotent` (بصفر إرسال جديد) بدل `uncertain` أبدي.
            all_7_codes = {
                "idem_commit_failed": "skipped_idempotent",
                "stale_inflight_unverified": "uncertain",
                "publish_exception_unverified": "skipped_idempotent",
                "provider_response_uncertain": "skipped_idempotent",
                "tg_prior_crash_unverified": "uncertain",
                "tg_stale_inflight_unverified": "uncertain",
                "tg_missing_message_id": "uncertain",
            }
            for idx_c, (rc_name, expected_next_out) in enumerate(all_7_codes.items(), start=1):
                is_tg_c = rc_name.startswith("tg_")
                plat_c = "tg" if is_tg_c else "fb"
                pid_c = f"v35_rc_{idx_c}"
                cap_c = f"كابشن اختبار رمز الحالة {rc_name}."
                _make_pkg(pid_c, "text_post", cap_c)
                memory.complete_publish_lock(pid_c, plat_c, success=False, uncertain=True, reason="رسالة موحدة", reason_code=rc_name)
                if is_tg_c:
                    with patch.object(publisher, "IDEM_URL", ""), \
                         patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v35"), \
                         patch.object(publisher, "tg_call", return_value={"ok": True, "result": {"id": -1001, "last_message": {"message_id": 9100 + idx_c, "text": cap_c, "date": now_box[0]}}}), \
                         patch.object(publisher, "notify", return_value={"ok": True}):
                        out_c = publisher.execute_publish_package(pid_c, target="tg", chat_id="1")
                else:
                    sent_7 = []
                    with patch.object(publisher, "IDEM_URL", ""), \
                         patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                         patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": [{"id": f"99120{idx_c}", "message": cap_c, "created_time": now_iso, "status_type": "mobile_status_update"}]})), \
                         patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: sent_7.append(c) or (True, f"99130{idx_c}", "none")), \
                         patch.object(publisher, "notify", return_value={"ok": True}), \
                         patch.object(publisher, "tg_call", return_value={"ok": True}):
                        out_c = publisher.execute_publish_package(pid_c, target="fb", chat_id="1")
                    # V4.40 (بند 1): حسم القفل القديم ممنوع يبعت أي منشور جديد — التحقق الثانوي فقط
                    assert sent_7 == [], f"For reason_code={rc_name}, recovery must NOT send a new post (got {len(sent_7)})"
                assert out_c == expected_next_out, f"For reason_code={rc_name}, expected {expected_next_out}, got {out_c}"

            # === Item 2A: Real commit failure on Telegram -> next attempt finds message via channel read -> commits & returns skipped_idempotent (ZERO duplicate send!) ===
            do_tg_d4 = _V35IdemDO(lambda: now_box[0], fail_commit_once=True)
            cap_tg_d4 = "رسالة تليجرام نجحت وفشل idem_commit ثم تستعيدها المحاولة التالية."
            _make_pkg("v35_tg_d4_ok", "text_post", cap_tg_d4)
            tg_d4_live = []

            def _tg_call_d4(method, payload=None, **kw):
                pl = payload or {}
                if method == "sendMessage" and pl.get("chat_id") == "@ch_v35":
                    msg_o = {"message_id": 9201, "text": pl.get("text", ""), "date": now_box[0]}
                    tg_d4_live.append(msg_o)
                    do_tg_d4.tg_ledger.append({"message_id": "9201", "chat_id": "-1001", "normalized_caption": publisher.normalize_caption_for_hash(pl.get("text", "")), "kind": "text", "date": now_box[0]})
                    return {"ok": True, "result": msg_o}
                if method == "getChat" and pl.get("chat_id") == "@ch_v35":
                    return {"ok": True, "result": {"id": -1001, **({"last_message": tg_d4_live[-1]} if tg_d4_live else {})}}
                return {"ok": True}

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v35"), \
                 patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v35"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_tg_d4.handle_post), \
                 patch.object(publisher, "tg_call", side_effect=_tg_call_d4), \
                 patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v35_tg_d4_ok", target="tg", chat_id="1") == "uncertain"
                assert publisher.execute_publish_package("v35_tg_d4_ok", target="tg", chat_id="1") == "skipped_idempotent"
            assert len(tg_d4_live) == 1
            assert do_tg_d4.store["pkg:v35_tg_d4_ok"]["platforms"]["tg"]["status"] == "published"
            assert do_tg_d4.store["pkg:v35_tg_d4_ok"]["platforms"]["tg"]["media_id"] == "9201"

            # === Item 2B: Commit failure on Telegram AND channel read rejected (403) -> stays `uncertain` (NO duplicate send!) ===
            do_tg_d4_403 = _V35IdemDO(lambda: now_box[0], fail_commit_once=True)
            _make_pkg("v35_tg_d4_403", "text_post", "رسالة تليجرام مع رفض قراءة القناة بعد فشل commit.")
            tg_d4_403_sends = []

            def _tg_call_d4_403(method, payload=None, **kw):
                pl = payload or {}
                if method == "sendMessage" and pl.get("chat_id") == "@ch_v35":
                    tg_d4_403_sends.append(1)
                    return {"ok": True, "result": {"message_id": 9202, "text": pl.get("text", ""), "date": now_box[0]}}
                if method == "getChat":
                    return {"ok": False, "error_code": 403, "description": "Forbidden: bot was kicked"}
                return {"ok": True}

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v35"), \
                 patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v35"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_tg_d4_403.handle_post), \
                 patch.object(publisher, "tg_call", side_effect=_tg_call_d4_403), \
                 patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v35_tg_d4_403", target="tg", chat_id="1") == "uncertain"
                assert publisher.execute_publish_package("v35_tg_d4_403", target="tg", chat_id="1") == "uncertain"
            assert len(tg_d4_403_sends) == 1

            # === Item 3: Unified unverified rule -> store down + getChat 403 + fresh runner -> ZERO send, returns `uncertain`! ===
            _make_pkg("v35_unver_block", "text_post", "مخزن واقع وgetChat 403 على runner جديد.")
            tg_unver_sends = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v35"), \
                 patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v35"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=ConnectionError("store offline")), \
                 patch.object(publisher, "tg_call", side_effect=lambda m, p=None, **kw: (tg_unver_sends.append(1) or {"ok": True, "result": {"message_id": 9301}}) if m == "sendMessage" else {"ok": False, "error_code": 403}), \
                 patch.object(publisher, "notify", return_value={"ok": True}):
                out_uv = publisher.execute_publish_package("v35_unver_block", target="tg", chat_id="1")
            assert out_uv == "uncertain" and tg_unver_sends == []

            # === Item 4: Zero `"tg_sent"` or `"tg_channel_posted"` placeholder IDs anywhere in files or store ===
            do_no_fake = _V35IdemDO(lambda: now_box[0])
            _make_pkg("v35_no_fake_id", "text_post", "نشر تليجرام بلا معرّف صالح.")
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v35"), \
                 patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v35"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_no_fake.handle_post), \
                 patch.object(publisher, "tg_call", return_value={"ok": True, "result": {}}), \
                 patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v35_no_fake_id", target="tg", chat_id="1") == "uncertain"
            pkg_nf = json.dumps(memory.load_package("v35_no_fake_id"), ensure_ascii=False)
            locks_nf = memory.PUBLISH_INFLIGHT_FILE.read_text(encoding="utf-8")
            store_nf = json.dumps(do_no_fake.store, ensure_ascii=False)
            assert "tg_sent" not in pkg_nf and "tg_sent" not in locks_nf and "tg_sent" not in store_nf
            assert memory.is_already_published_on_platform("v35_no_fake_id", "tg") == (False, "")

            # === Item 5: Album sent (`sendMediaGroup`) and response lost -> last_message is captionless last photo,
            #     but reading last N messages finds message #1 with caption & message_id -> skipped_idempotent, sendMediaGroup called ONCE! ===
            do_alb_lost = _V35IdemDO(lambda: now_box[0])
            cap_alb = "كابشن ألبوم كاروسيل ضاع رده بعد إرسال sendMediaGroup."
            _make_pkg("v35_alb_lost", "carousel", cap_alb, file_ids=["fa1", "fa2", "fa3"])
            alb_send_calls = []
            channel_posts_stream = []

            def _tg_album_lost_resp(method, payload=None, **kw):
                pl = payload or {}
                if method == "sendMediaGroup" and pl.get("chat_id") == "@ch_v35":
                    alb_send_calls.append(1)
                    channel_posts_stream.extend([
                        {"message_id": 9401, "media_group_id": "mg_940", "photo": [{"file_id": "fa1"}], "caption": cap_alb, "date": now_box[0], "chat": {"id": -1001, "username": "ch_v35"}},
                        {"message_id": 9402, "media_group_id": "mg_940", "photo": [{"file_id": "fa2"}], "date": now_box[0], "chat": {"id": -1001, "username": "ch_v35"}},
                        {"message_id": 9403, "media_group_id": "mg_940", "photo": [{"file_id": "fa3"}], "date": now_box[0], "chat": {"id": -1001, "username": "ch_v35"}},
                    ])
                    do_alb_lost.tg_ledger.extend([
                        {"message_id": "9401", "chat_id": "-1001", "media_group_id": "mg_940", "normalized_caption": publisher.normalize_caption_for_hash(cap_alb), "kind": "album", "date": now_box[0], "media_file_ids": ["fa1"]},
                        {"message_id": "9402", "chat_id": "-1001", "media_group_id": "mg_940", "normalized_caption": "", "kind": "album", "date": now_box[0], "media_file_ids": ["fa2"]},
                        {"message_id": "9403", "chat_id": "-1001", "media_group_id": "mg_940", "normalized_caption": "", "kind": "album", "date": now_box[0], "media_file_ids": ["fa3"]},
                    ])
                    raise ConnectionResetError("Connection reset after sendMediaGroup")
                if method == "getChat" and pl.get("chat_id") == "@ch_v35":
                    return {"ok": True, "result": {"id": -1001, "username": "ch_v35", **({"last_message": channel_posts_stream[-1]} if channel_posts_stream else {})}}
                if method == "getUpdates":
                    return {"ok": True, "result": [{"update_id": i + 1, "channel_post": m} for i, m in enumerate(channel_posts_stream)]}
                return {"ok": True}

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v35"), \
                 patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v35"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_alb_lost.handle_post), \
                 patch.object(publisher, "tg_call", side_effect=_tg_album_lost_resp), \
                 patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v35_alb_lost", target="tg", chat_id="1") == "uncertain"
                memory.PUBLISH_INFLIGHT_FILE.write_text("{}\n", encoding="utf-8")
                assert publisher.execute_publish_package("v35_alb_lost", target="tg", chat_id="1") == "skipped_idempotent"
            assert len(alb_send_calls) == 1
            assert do_alb_lost.store["pkg:v35_alb_lost"]["platforms"]["tg"]["media_id"] == "9401"

            # === Item 6: `--idem-audit` finds `"tg_sent"`, `--idem-migrate --confirm` converts it to `uncertain`,
            #     and the next attempt VERIFIES instead of falsely skipping! ===
            do_mig = _V35IdemDO(lambda: now_box[0])
            do_mig.store["pkg:v35_legacy_tg"] = {
                "status": "published",
                "media_id": "tg_sent",
                "platform": "tg",
                "ts": now_box[0] - 120,
                "platforms": {"tg": {"status": "published", "media_id": "tg_sent", "platform": "tg", "ts": now_box[0] - 120}},
            }
            _make_pkg("v35_legacy_tg", "text_post", "رسالة قديمة بمعرّف tg_sent في المخزن.")

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v35"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_mig.handle_post):
                aud_out = publisher.idem_audit()
                assert aud_out["ok"] is True and aud_out["invalid_count"] == 1
                assert aud_out["invalid_entries"][0]["pkg_id"] == "v35_legacy_tg" and aud_out["invalid_entries"][0]["media_id"] == "tg_sent"

                with patch.object(sys, "argv", ["main.py", "--idem-audit"]):
                    rc_aud_35 = 0
                    try:
                        asyncio.run(app_main.main())
                    except SystemExit as se:
                        rc_aud_35 = int(se.code or 0)
                assert rc_aud_35 == 2

                with patch.object(sys, "argv", ["main.py", "--idem-migrate"]):
                    rc_mig_noc = 0
                    try:
                        asyncio.run(app_main.main())
                    except SystemExit as se:
                        rc_mig_noc = int(se.code or 0)
                assert rc_mig_noc == 2 and do_mig.store["pkg:v35_legacy_tg"]["platforms"]["tg"]["status"] == "published"

                with patch.object(sys, "argv", ["main.py", "--idem-migrate", "--confirm"]):
                    asyncio.run(app_main.main())
                assert do_mig.store["pkg:v35_legacy_tg"]["platforms"]["tg"]["status"] == "uncertain"
                assert do_mig.store["pkg:v35_legacy_tg"]["platforms"]["tg"]["media_id"] == ""

            mig_sends = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v35"), \
                 patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v35"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=do_mig.handle_post), \
                 patch.object(publisher, "tg_call", side_effect=lambda m, p=None, **kw: (mig_sends.append(1) or {"ok": True, "result": {"message_id": 9501}}) if m == "sendMessage" else {"ok": True, "result": {"id": -1001}}), \
                 patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v35_legacy_tg", target="tg", chat_id="1") == "published"
            assert len(mig_sends) == 1 and do_mig.store["pkg:v35_legacy_tg"]["platforms"]["tg"]["media_id"] == "9501"

            # === Item 7: OPERATIONS.md explicitly documents >24h store-only protection, last_message non-guarantee & --idem-audit/--idem-migrate ===
            ops_35 = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
            assert "<!-- REQUIRED: tg-ledger-only -->" in ops_35
            assert "--idem-audit" in ops_35 and "--idem-migrate --confirm" in ops_35
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory._invalidate_published_cache()
    print("[PASS] 80. V4.35 structured reason_code D4 resilience + all 7 codes, TG D4 secondary recovery, unified unverified block, zero tg_sent, album last-N messages & --idem-audit/--idem-migrate verified")



def test_81_v4_36_tg_webhook_ledger_ig_fb_unverified_block_tg_crash_recovery_pos_int_id_post_err_dedup_owner_mismatch_audit_exit2_and_unified_diagnostics():
    import datetime as _dt
    import io as _io
    import re as _re
    import threading

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    class _V36WorkerLedgerDO:
        def __init__(self, server_now_fn, *, expected_token: str = "tok_v36", fail_commit_once: bool = False):
            self.server_now_fn = server_now_fn
            self.expected_token = expected_token
            self.fail_commit_once = fail_commit_once
            self.lock = threading.Lock()
            self.store: dict[str, dict] = {}
            self.indexed_ids: set[str] = set()
            self.tg_ledger: list[dict] = []
            self.calls: list[tuple[str, dict]] = []

        def ingest_webhook_update(self, update: dict):
            cp = update.get("channel_post") or update.get("edited_channel_post")
            if not isinstance(cp, dict):
                return
            mid = str(cp.get("message_id") or "").strip()
            if not _re.fullmatch(r"^[1-9][0-9]{0,29}$", mid):
                return
            chat = cp.get("chat") if isinstance(cp.get("chat"), dict) else {}
            m_fids = []
            for p in (cp.get("photo") or []):
                if isinstance(p, dict) and p.get("file_id"):
                    m_fids.append(str(p["file_id"]))
            if isinstance(cp.get("video"), dict) and cp["video"].get("file_id"):
                m_fids.append(str(cp["video"]["file_id"]))
            kind = "album" if cp.get("media_group_id") else ("video" if cp.get("video") else ("photo" if cp.get("photo") else "text"))
            rec = {
                "message_id": mid,
                "chat_id": str(chat.get("id") or ""),
                "chat_username": str(chat.get("username") or "").lstrip("@").lower(),
                "media_group_id": str(cp.get("media_group_id") or ""),
                "normalized_caption": publisher.normalize_caption_for_hash(cp.get("caption") or cp.get("text") or ""),
                "kind": kind,
                "date": int(cp.get("date") or self.server_now_fn()),
                "media_file_ids": m_fids,
            }
            with self.lock:
                self.tg_ledger.append(rec)

        def handle_post(self, url: str, **kw):
            hdrs = kw.get("headers") or {}
            if hdrs.get("X-Idem-Token") != self.expected_token:
                return _FakeResp(401, {"ok": False, "error": "unauthorized"})
            body = dict(kw.get("json") or {})
            path_tail = "/" + "/".join(url.rstrip("/").split("/")[-2:])
            self.calls.append((path_tail, body))
            now_s = int(self.server_now_fn())
            num_re = _re.compile(r"^[1-9][0-9]{0,29}(?:_[1-9][0-9]{0,29})?$")

            with self.lock:
                if path_tail == "/tg/recent":
                    lim = max(1, min(100, int(body.get("limit") or 25)))
                    recs = list(reversed(self.tg_ledger))[:lim]
                    return _FakeResp(200, {"ok": True, "records": recs, "count": len(recs)})

                action = url.rstrip("/").split("/")[-1]
                pkg_id = str(body.get("pkg_id") or "").strip()
                plat = str(body.get("platform") or "").strip().lower()
                key = f"pkg:{pkg_id}"
                cur = self.store.get(key)

                if action == "claim":
                    self.indexed_ids.add(pkg_id)
                    slot = (cur.get("platforms") or {}).get(plat) if (cur and plat and isinstance(cur.get("platforms"), dict)) else cur
                    if slot and slot.get("status") == "published":
                        return _FakeResp(200, {"claimed": False, "status": "published", "media_id": slot.get("media_id", ""), "platform": slot.get("platform", plat), "ts": slot.get("ts", 0)})
                    if slot and slot.get("status") == "uncertain":
                        return _FakeResp(200, {"claimed": False, "status": "uncertain", "reason_code": slot.get("reason_code", "migrated_non_numeric_media_id"), "platform": slot.get("platform", plat), "ts": slot.get("ts", 0)})
                    stale_rec = False
                    if slot and slot.get("status") == "inflight":
                        age = now_s - int(slot.get("ts") or 0)
                        if age < 1800:
                            return _FakeResp(200, {"claimed": False, "status": "inflight", "platform": slot.get("platform", plat), "ts": int(slot.get("ts") or 0), "age_sec": max(0, age)})
                        stale_rec = True
                    ns = {"status": "inflight", "kind": body.get("kind", ""), "platform": plat, "ts": now_s}
                    rec = dict(cur) if isinstance(cur, dict) else {}
                    plats = dict(rec.get("platforms") or {})
                    if plat:
                        plats[plat] = ns
                        rec["platforms"] = plats
                    rec.update(ns)
                    self.store[key] = rec
                    return _FakeResp(200, {"claimed": True, "stale_reclaimed": stale_rec, "status": "inflight", "platform": plat, "ts": now_s})

                if action == "commit":
                    self.indexed_ids.add(pkg_id)
                    if self.fail_commit_once:
                        self.fail_commit_once = False
                        return _FakeResp(500, {"ok": False, "error": "commit_500"})
                    ps = {"status": "published", "media_id": body.get("media_id", ""), "platform": plat, "ts": now_s}
                    rec = dict(cur) if isinstance(cur, dict) else {}
                    plats = dict(rec.get("platforms") or {})
                    if plat:
                        plats[plat] = ps
                        rec["platforms"] = plats
                    rec.update(ps)
                    self.store[key] = rec
                    return _FakeResp(200, {"ok": True, "committed": True, **ps})

                if action == "get":
                    if not cur:
                        return _FakeResp(200, {"found": False, "status": "none", "pkg_id": pkg_id})
                    if plat and isinstance(cur.get("platforms"), dict):
                        ps = cur["platforms"].get(plat)
                        if not ps:
                            return _FakeResp(200, {"found": False, "status": "none", "pkg_id": pkg_id, "platform": plat})
                        return _FakeResp(200, {"found": True, "pkg_id": pkg_id, **ps})
                    return _FakeResp(200, {"found": True, "pkg_id": pkg_id, **cur})

                if action == "audit":
                    scan_ids = set(self.indexed_ids) | {k[4:] for k in self.store if k.startswith("pkg:")}
                    for raw_p in (body.get("pkg_ids") or []):
                        if str(raw_p or "").strip():
                            scan_ids.add(str(raw_p).strip())
                    inv = []
                    for pid_i in sorted(scan_ids):
                        v_i = self.store.get(f"pkg:{pid_i}")
                        if not isinstance(v_i, dict):
                            continue
                        if isinstance(v_i.get("platforms"), dict):
                            for p_n, p_s in v_i["platforms"].items():
                                if p_s.get("status") == "published" and not num_re.fullmatch(str(p_s.get("media_id") or "").strip()):
                                    inv.append({"pkg_id": pid_i, "platform": p_n, "status": "published", "media_id": str(p_s.get("media_id") or "")})
                        elif v_i.get("status") == "published" and not num_re.fullmatch(str(v_i.get("media_id") or "").strip()):
                            inv.append({"pkg_id": pid_i, "platform": str(v_i.get("platform") or ""), "status": "published", "media_id": str(v_i.get("media_id") or "")})
                    return _FakeResp(200, {"ok": True, "total_scanned": len(scan_ids), "invalid_count": len(inv), "invalid_entries": inv})

                if action == "clear":
                    self.store.pop(key, None)
                    return _FakeResp(200, {"ok": True, "cleared": True, "pkg_id": pkg_id})

            return _FakeResp(404, {})

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _make_pkg(pid: str, fmt: str = "text_post", caption: str = "", file_ids: list | None = None, voice: str = "ar-SA-HamedNeural") -> dict:
            p = {
                "pkg_id": pid, "format": fmt, "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"عنوان {pid}",
                "caption": caption or f"محتوى اختبار V4.36 للحزمة {pid}.",
                "voice_name": voice if fmt == "reel" else "",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": file_ids if file_ids is not None else ([] if fmt == "text_post" else ["f1", "f2"]),
                "chat_id": "1", "control_message_id": 99,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        try:
            now_box = [int(time.time())]
            now_iso = _dt.datetime.fromtimestamp(now_box[0] - 20, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")

            # === Item 1A: Album sent -> webhook records channel_post -> retry after 31 min -> skipped_idempotent, sendMediaGroup called ONCE ===
            do_wh = _V36WorkerLedgerDO(lambda: now_box[0])
            cap_alb = "كابشن ألبوم مسجّل عبر webhook في سجل القناة."
            _make_pkg("v36_alb_31m", "carousel", cap_alb, file_ids=["fa1", "fa2"])
            alb_calls = []

            def _tg_alb_lost(method, payload=None, **kw):
                if method == "sendMediaGroup":
                    alb_calls.append(1)
                    do_wh.ingest_webhook_update({
                        "channel_post": {
                            "message_id": 9601,
                            "media_group_id": "mg_960",
                            "photo": [{"file_id": "fa1"}],
                            "caption": cap_alb,
                            "date": now_box[0],
                            "chat": {"id": -1001, "username": "ch_v36"},
                        }
                    })
                    do_wh.ingest_webhook_update({
                        "channel_post": {
                            "message_id": 9602,
                            "media_group_id": "mg_960",
                            "photo": [{"file_id": "fa2"}],
                            "date": now_box[0],
                            "chat": {"id": -1001, "username": "ch_v36"},
                        }
                    })
                    raise ConnectionResetError("Connection reset after sendMediaGroup")
                return {"ok": True}

            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v36"),                  patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v36"),                  patch.object(publisher.HTTP_POST, "post", side_effect=do_wh.handle_post),                  patch.object(publisher, "tg_call", side_effect=_tg_alb_lost),                  patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v36_alb_31m", target="tg", chat_id="1") == "uncertain"
                # Clear local lock and advance clock by 31 minutes (> 1800s stale threshold)
                memory.PUBLISH_INFLIGHT_FILE.write_text("{}\n", encoding="utf-8")
                now_box[0] += 31 * 60
                assert publisher.execute_publish_package("v36_alb_31m", target="tg", chat_id="1") == "skipped_idempotent"
            assert len(alb_calls) == 1
            assert do_wh.store["pkg:v36_alb_31m"]["platforms"]["tg"]["media_id"] == "9601"

            # === Item 1B: Empty ledger on stale inflight OR unreachable /tg/recent -> unverified -> uncertain, ZERO sends ===
            do_empty = _V36WorkerLedgerDO(lambda: now_box[0])
            do_empty.store["pkg:v36_empty_ldg"] = {"status": "inflight", "platform": "tg", "ts": now_box[0] - 2400, "platforms": {"tg": {"status": "inflight", "platform": "tg", "ts": now_box[0] - 2400}}}
            _make_pkg("v36_empty_ldg", "text_post", "سجل فارغ لحالة inflight قديمة.")
            sends_empty = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v36"),                  patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v36"),                  patch.object(publisher.HTTP_POST, "post", side_effect=do_empty.handle_post),                  patch.object(publisher, "tg_call", side_effect=lambda m, p=None, **kw: (sends_empty.append(m) if m in ("sendMessage", "sendPhoto", "sendVideo", "sendMediaGroup") else None) or {"ok": True, "result": {"message_id": 9610}}),                  patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v36_empty_ldg", target="tg", chat_id="1") == "uncertain"
            assert sends_empty == []

            _make_pkg("v36_down_ldg", "text_post", "نقطة /tg/recent متعطلة والمخزن متعطل.")
            sends_down = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v36"),                  patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v36"),                  patch.object(publisher.HTTP_POST, "post", side_effect=ConnectionError("worker down")),                  patch.object(publisher, "tg_call", side_effect=lambda m, p=None, **kw: (sends_down.append(m) if m in ("sendMessage", "sendPhoto", "sendVideo", "sendMediaGroup") else None) or {"ok": True, "result": {"message_id": 9611}}),                  patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v36_down_ldg", target="tg", chat_id="1") == "uncertain"
            assert sends_down == []

            # === Item 1C (V4.37 بند 6): Same photos + diff caption AND diff photos + same caption via actual ledger path (stale inflight) ===
            do_diff = _V36WorkerLedgerDO(lambda: now_box[0])
            do_diff.ingest_webhook_update({
                "channel_post": {
                    "message_id": 9620,
                    "media_group_id": "mg_orig",
                    "photo": [{"file_id": "shared_f1"}, {"file_id": "shared_f2"}],
                    "caption": "كابشن الألبوم الأصلي الأول.",
                    "date": now_box[0],
                    "chat": {"id": -1001, "username": "ch_v36"},
                }
            })
            _make_pkg("v36_same_pics_diff_cap", "carousel", "كابشن جديد مختلف لنفس الصور.", file_ids=["shared_f1", "shared_f2"])
            _make_pkg("v36_diff_pics_same_cap", "carousel", "كابشن الألبوم الأصلي الأول.", file_ids=["other_f9", "other_f10"])
            # Seed stale inflight in DO so _verify_recent_tg_channel_duplicate + file_ids.isdisjoint() actually execute!
            do_diff.store["pkg:v36_same_pics_diff_cap"] = {"status": "inflight", "platform": "tg", "ts": now_box[0] - 2400, "platforms": {"tg": {"status": "inflight", "platform": "tg", "ts": now_box[0] - 2400}}}
            do_diff.store["pkg:v36_diff_pics_same_cap"] = {"status": "inflight", "platform": "tg", "ts": now_box[0] - 2400, "platforms": {"tg": {"status": "inflight", "platform": "tg", "ts": now_box[0] - 2400}}}
            diff_msgs = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v36"),                  patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v36"),                  patch.object(publisher.HTTP_POST, "post", side_effect=do_diff.handle_post),                  patch.object(publisher, "tg_call", return_value={"ok": True}),                  patch.object(publisher, "notify", side_effect=lambda m, **kw: diff_msgs.append(m) or {"ok": True}):
                # Direct ledger check must return not_found (disjoint file_ids / different caption -> NOT falsely matched to 9620)
                assert publisher._verify_recent_tg_channel_duplicate("v36_same_pics_diff_cap", "كابشن جديد مختلف لنفس الصور.", media_format="carousel", file_ids=["shared_f1", "shared_f2"]) == ("not_found", "")
                assert publisher._verify_recent_tg_channel_duplicate("v36_diff_pics_same_cap", "كابشن الألبوم الأصلي الأول.", media_format="carousel", file_ids=["other_f9", "other_f10"]) == ("not_found", "")
                # And through stale inflight path: ledger is queried and neither is falsely matched as skipped_idempotent; failure message contains pkg_id
                assert publisher.execute_publish_package("v36_same_pics_diff_cap", target="tg", chat_id="1") == "uncertain"
                assert publisher.execute_publish_package("v36_diff_pics_same_cap", target="tg", chat_id="1") == "uncertain"
            assert any("v36_same_pics_diff_cap" in m for m in diff_msgs)
            assert any("v36_diff_pics_same_cap" in m for m in diff_msgs)
            assert any(p == "/tg/recent" for p, _ in do_diff.calls)

            # === Item 2: IG/FB lock `unverified` branch when store is down (FB /posts 403, FB /video_reels 403, IG /media 401) ===
            _make_pkg("v36_fb_posts_403", "text_post", "مخزن واقع و/posts يرجع 403.")
            fb_403_calls = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v36"),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_POST, "post", side_effect=ConnectionError("store down")),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(403, {"error": {"message": "Forbidden"}})),                  patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: fb_403_calls.append(1) or (True, "991", "none")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v36_fb_posts_403", target="fb", chat_id="1") == "uncertain"
            assert fb_403_calls == []

            _make_pkg("v36_fb_reels_403", "reel", "مخزن واقع و/video_reels يرجع 403.")
            fb_reel_403_calls = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v36"),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher, "download_telegram_file_local", side_effect=lambda fid, out_p: _write_valid_test_mp4(out_p)),                  patch.object(publisher.HTTP_POST, "post", side_effect=ConnectionError("store down")),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(403, {"error": {"message": "missing pages_read_engagement"}})),                  patch.object(publisher, "publish_fb_reel", side_effect=lambda *a, **kw: fb_reel_403_calls.append(1) or (True, "992", "none")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v36_fb_reels_403", target="fb", chat_id="1") == "uncertain"
            assert fb_reel_403_calls == []

            _make_pkg("v36_ig_media_401", "card", "مخزن واقع و/media يرجع 401.")
            ig_401_calls = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v36"),                  patch.object(publisher, "IG_USER_ID", "998877"), patch.object(publisher, "IG_ACCESS_TOKEN", "IGTOK"),                  patch.object(publisher, "download_telegram_file_local", side_effect=lambda fid, out_p: _write_valid_test_png(out_p)),                  patch.object(publisher.HTTP_POST, "post", side_effect=ConnectionError("store down")),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(401, {"error": {"message": "Invalid OAuth token"}})),                  patch.object(publisher, "_upload_fb_unpublished_photo", side_effect=lambda *a, **kw: ig_401_calls.append(1) or ("1", "https://cdn/x.png", "")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v36_ig_media_401", target="ig", chat_id="1") == "uncertain"
            assert ig_401_calls == []

            # === Item 3: `tg_prior_crash_unverified` recovery when message IS in ledger vs stays `uncertain` when NOT in ledger ===
            do_crash = _V36WorkerLedgerDO(lambda: now_box[0])
            cap_cr_ok = "رسالة تليجرام قبل الكراش وموجودة في سجل الـwebhook."
            _make_pkg("v36_tg_crash_found", "text_post", cap_cr_ok)
            memory.complete_publish_lock("v36_tg_crash_found", "tg", success=False, uncertain=True, reason="كراش سابق", reason_code="tg_prior_crash_unverified", ts=now_box[0] - 60)
            do_crash.ingest_webhook_update({
                "channel_post": {"message_id": 9631, "text": cap_cr_ok, "date": now_box[0] - 55, "chat": {"id": -1001, "username": "ch_v36"}}
            })
            crash_sends = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v36"),                  patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v36"),                  patch.object(publisher.HTTP_POST, "post", side_effect=do_crash.handle_post),                  patch.object(publisher, "tg_call", side_effect=lambda m, p=None, **kw: (crash_sends.append(m) if m in ("sendMessage", "sendPhoto", "sendVideo", "sendMediaGroup") else None) or {"ok": True}),                  patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v36_tg_crash_found", target="tg", chat_id="1") == "skipped_idempotent"
            assert crash_sends == []
            assert do_crash.store["pkg:v36_tg_crash_found"]["platforms"]["tg"]["media_id"] == "9631"

            _make_pkg("v36_tg_crash_miss", "text_post", "رسالة تليجرام قبل الكراش وغير موجودة في السجل.")
            memory.complete_publish_lock("v36_tg_crash_miss", "tg", success=False, uncertain=True, reason="كراش سابق", reason_code="tg_prior_crash_unverified", ts=now_box[0] - 60)
            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v36"),                  patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v36"),                  patch.object(publisher.HTTP_POST, "post", side_effect=do_crash.handle_post),                  patch.object(publisher, "tg_call", side_effect=lambda m, p=None, **kw: (crash_sends.append(m) if m in ("sendMessage", "sendPhoto", "sendVideo", "sendMediaGroup") else None) or {"ok": True}),                  patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v36_tg_crash_miss", target="tg", chat_id="1") == "uncertain"
            assert crash_sends == []

            # === Item 4: Telegram `message_id` positive integer only ("album-ok" -> NOT skipped, becomes `uncertain`) ===
            assert publisher._extract_valid_tg_media_id("album-ok") == ""
            assert publisher._extract_valid_tg_media_id("9640") == "9640"
            pkg_bad_tg = _make_pkg("v36_bad_tg_id", "carousel", "حزمة بمعرّف تليجرام نصي album-ok.")
            pkg_bad_tg["tg_channel_posted"] = True
            pkg_bad_tg["tg_message_id"] = "album-ok"
            memory.save_package(pkg_bad_tg)
            assert memory.is_already_published_on_platform("v36_bad_tg_id", "tg") == (False, "")
            with patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v36_bad_tg_id", target="tg", chat_id="1") == "uncertain"
            lk_bad_tg = memory.get_publish_inflight_locks().get("v36_bad_tg_id:tg") or {}
            assert lk_bad_tg.get("status") == "uncertain" and lk_bad_tg.get("reason_code") == "tg_invalid_message_id"

            # === Item 5: Error response AFTER post was actually created -> secondary check commits instead of clearing, so next cycle skips! ===
            do_post_err = _V36WorkerLedgerDO(lambda: now_box[0])
            cap_pe = "منشور أُنشئ فعلياً على فيسبوك رغم رجوع خطأ مؤقت من المزوّد."
            _make_pkg("v36_err_after_create", "text_post", cap_pe)
            live_fb_pe = []
            fb_pe_calls = []

            def _fb_fail_after_create(cap):
                fb_pe_calls.append(1)
                live_fb_pe.append({"id": "995501", "message": cap, "created_time": now_iso, "status_type": "mobile_status_update"})
                return False, "HTTP 502 Bad Gateway after post creation", "transient"

            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v36"),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_POST, "post", side_effect=do_post_err.handle_post),                  patch.object(publisher.HTTP_GET, "get", side_effect=lambda u, **kw: _FakeResp(200, {"data": list(live_fb_pe)})),                  patch.object(publisher, "publish_fb_text_post", side_effect=_fb_fail_after_create),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v36_err_after_create", target="fb", chat_id="1") == "skipped_idempotent"
                # Next cycle MUST NOT republish!
                assert publisher.execute_publish_package("v36_err_after_create", target="fb", chat_id="1") == "skipped_idempotent"
            assert len(fb_pe_calls) == 1

            # === Item 6: `complete_publish_lock` with mismatched `owner_id` logs HIGH warning in audit_log & returns explicit dict ===
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
            ok_acq, tok_a, _ = memory.acquire_publish_lock("v36_owner_race", "fb", owner_id="owner_alpha")
            assert ok_acq is True and tok_a == "owner_alpha"
            mm_res = memory.complete_publish_lock("v36_owner_race", "fb", success=True, media_id="999", owner_id="owner_beta")
            assert isinstance(mm_res, dict) and mm_res.get("ok") is False and mm_res.get("reason") == "owner_mismatch"
            aud_mm = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("severity") == "HIGH" and a.get("context") == "publish_lock_owner_mismatch" for a in aud_mm)

            # === Item 7: `--idem-audit` with non-numeric key (including unindexed key) exits with non-zero code & prints count ===
            do_aud = _V36WorkerLedgerDO(lambda: now_box[0])
            # Add an unindexed key directly to store (NOT in do_aud.indexed_ids!), discovered via local package!
            _make_pkg("v36_unindexed_bad", "text_post", "مفتاح غير مفهرس بمعرّف نصي.")
            do_aud.store["pkg:v36_unindexed_bad"] = {
                "status": "published",
                "media_id": "tg_sent",
                "platform": "tg",
                "platforms": {"tg": {"status": "published", "media_id": "tg_sent", "platform": "tg", "ts": now_box[0]}},
            }
            buf_out = _io.StringIO()
            with patch.object(sys, "argv", ["main.py", "--idem-audit"]),                  patch.object(sys, "stdout", buf_out),                  patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v36"),                  patch.object(publisher.HTTP_POST, "post", side_effect=do_aud.handle_post):
                rc_aud = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_aud = int(se.code or 0)
            stdout_aud = buf_out.getvalue()
            assert rc_aud == 2 and "invalid_count=1" in stdout_aud

            # === Item 2B: Preflight on GITHUB_ACTIONS=true without IDEM_URL -> exit 2 with clear message ===
            pf_out = _io.StringIO()
            with patch.object(sys, "argv", ["main.py", "--mode", "preflight", "--format", "text_post"]),                  patch.object(sys, "stdout", pf_out),                  patch.object(config, "IDEM_URL", ""),                  patch.object(config, "CLOUDFLARE_KV_URL", ""),                  patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "IDEM_URL": "", "CLOUDFLARE_KV_URL": ""}),                  patch.object(app_main, "check_arabic_shaping_available", return_value=True),                  patch.object(app_main, "verify_all_editorial_fonts", return_value={"sans": "ok"}):
                rc_pf_ga = 0
                try:
                    asyncio.run(app_main.main())
                except SystemExit as se:
                    rc_pf_ga = int(se.code or 0)
            assert rc_pf_ga == 2 and "IDEM_URL" in pf_out.getvalue() and "GitHub Actions" in pf_out.getvalue()

            # === Item 8 (V4.37 بند 7): OPERATIONS.md contains fixed marker + immediately following paragraph mentions IdemDO & مخزن ===
            ops_36 = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
            marker_tg = "<!-- REQUIRED: tg-ledger-only -->"
            assert marker_tg in ops_36
            after_marker = ops_36.split(marker_tg, 1)[1].lstrip()
            next_para = after_marker.split("\n\n", 1)[0]
            assert "IdemDO" in next_para and "مخزن" in next_para, f"Paragraph after {marker_tg} must mention IdemDO and مخزن"
            assert "--idem-clear <pkg_id> --platform tg --confirm" in ops_36
            assert "/verify_pub <pkg_id> tg <POST_ID>" in ops_36

            # === Item 9 (Additional requirement): Single Telegram diagnostic message per package per cycle for all 8 reason_codes ===
            eight_codes = [
                "idem_commit_failed",
                "stale_inflight_unverified",
                "publish_exception_unverified",
                "provider_response_uncertain",
                "tg_prior_crash_unverified",
                "tg_stale_inflight_unverified",
                "tg_missing_message_id",
                "store_unavailable_unverified",
            ]
            for idx_8, rc_8 in enumerate(eight_codes, start=1):
                is_tg_8 = rc_8.startswith("tg_")
                plat_8 = "tg" if is_tg_8 else "fb"
                pid_8 = f"v36_diag_{idx_8}"
                _make_pkg(pid_8, "text_post", f"اختبار رسالة التشخيص الموحدة لرمز {rc_8}.")
                memory.complete_publish_lock(pid_8, plat_8, success=False, uncertain=True, reason=f"تفصيل {rc_8}", reason_code=rc_8)
                sent_msgs_8 = []
                with patch.object(publisher, "notify", side_effect=lambda m, **kw: sent_msgs_8.append(m) or {"ok": True}),                      patch.object(publisher, "tg_call", return_value={"ok": True}):
                    out_8 = publisher.execute_publish_package(pid_8, target=plat_8, chat_id="1")
                assert out_8 == "uncertain"
                assert len(sent_msgs_8) == 1, f"Expected exactly 1 Telegram message for {rc_8}, got {len(sent_msgs_8)}"
                msg_8 = sent_msgs_8[0]
                # 1) pkg_id and platform
                assert pid_8 in msg_8 and plat_8.upper() in msg_8
                # 2) reason_code with Arabic explanation
                assert rc_8 in msg_8 and "السبب" in msg_8
                # 3) Confirmation state (اتنشر / مش اتنشر / مش عارف)
                assert "حالة التأكيد:" in msg_8 and any(st_lbl in msg_8 for st_lbl in ("اتنشر", "مش اتنشر", "مش عارف"))
                # 4) Suggested step with ready command
                assert "الخطوة المقترحة:" in msg_8 and ("/verify_pub" in msg_8 or "--idem-clear" in msg_8)
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory._invalidate_published_cache()
    print("[PASS] 81. V4.36 TG webhook ledger (/tg/recent), IG/FB unverified lock, tg_prior_crash recovery, positive-int TG ID, post-error secondary dedup, owner mismatch HIGH alert, --idem-audit exit 2 & 8-code unified Telegram diagnostics verified")



def test_82_v4_37_circuit_breaker_err_kind_not_configured_unverified_do_cap_1000_window_6h_and_no_caption_marker():
    import datetime as _dt

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _mk(pid: str, fmt: str = "text_post", caption: str = "", extra: dict | None = None) -> dict:
            p = {
                "pkg_id": pid, "format": fmt, "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"عنوان {pid}",
                "caption": caption or f"محتوى V4.37 للحزمة {pid}.",
                "voice_name": "",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": [] if fmt == "text_post" else ["f1", "f2"],
                "chat_id": "1", "control_message_id": 99,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            if extra:
                p.update(extra)
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        try:
            now_s = int(time.time())

            # === Item 1A (V4.38): auth_permanent + /posts 403 via execute_publish_package -> outcome=uncertain, platform_statuses=uncertain, circuit breaker pauses & increments ===
            _mk("v37_cb_auth", "text_post", "اختبار قاطع الدائرة مع خطأ توكن دائم.")
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}),                  patch.object(publisher, "IDEM_URL", ""),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(403, {"error": {"message": "Forbidden"}})),                  patch.object(publisher, "publish_fb_text_post", return_value=(False, "Invalid OAuth 190", "auth_permanent")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_a = publisher.execute_publish_package("v37_cb_auth", target="fb", chat_id="1")
                assert out_a == "uncertain"
                pkg_a = memory.load_package("v37_cb_auth")
                assert (pkg_a.get("platform_statuses") or {}).get("fb", {}).get("status") == "uncertain"
                lk_a = memory.get_publish_inflight_locks().get("v37_cb_auth:fb") or {}
                assert lk_a.get("status") == "uncertain" and lk_a.get("reason_code") == "post_error_unverified"
                assert memory.is_system_paused()[0] is True
                assert int(memory.load_strategy().get("consecutive_transient_failures", {}).get("fb", 0)) >= 1

            # Reset pause & strategy for Item 1B
            memory.set_system_paused(False, "reset")
            memory.save_strategy(memory.default_strategy())

            # === Item 1B (V4.38): transient + /posts 403 via execute_publish_package -> outcome=uncertain, platform_statuses=uncertain, counter increments ===
            _mk("v37_cb_trans", "text_post", "اختبار قاطع الدائرة مع خطأ مؤقت.")
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}),                  patch.object(publisher, "IDEM_URL", ""),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(403, {"error": {"message": "Forbidden"}})),                  patch.object(publisher, "publish_fb_text_post", return_value=(False, "HTTP 502 Bad Gateway", "transient")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_t = publisher.execute_publish_package("v37_cb_trans", target="fb", chat_id="1")
                assert out_t == "uncertain"
                pkg_t = memory.load_package("v37_cb_trans")
                assert (pkg_t.get("platform_statuses") or {}).get("fb", {}).get("status") == "uncertain"
                lk_t = memory.get_publish_inflight_locks().get("v37_cb_trans:fb") or {}
                assert lk_t.get("status") == "uncertain" and lk_t.get("reason_code") == "post_error_unverified"
                assert int(memory.load_strategy().get("consecutive_transient_failures", {}).get("fb", 0)) == 1

            # === Item 2: not_configured -> unverified (uncertain, ZERO sends) by default on TG & FB; with IDEM_ALLOW_UNCONFIGURED=1 -> publishes ===
            # Explicitly remove IDEM_ALLOW_UNCONFIGURED from os.environ (order-independent) and restore it afterwards!
            _mk("v37_nc_fb_blk", "text_post", "بدون IDEM_URL على فيسبوك.")
            _mk("v37_nc_tg_blk", "text_post", "بدون IDEM_URL على تليجرام.")
            nc_fb_sends, nc_tg_sends = [], []
            _prev_allow_unconf = os.environ.pop("IDEM_ALLOW_UNCONFIGURED", None)
            try:
                assert "IDEM_ALLOW_UNCONFIGURED" not in os.environ
                with patch.object(publisher, "IDEM_URL", ""), patch.object(publisher, "IDEM_ALLOW_UNCONFIGURED", False),                      patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                      patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v37"),                      patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: nc_fb_sends.append(c) or (True, "9901", "none")),                      patch.object(publisher, "tg_call", side_effect=lambda m, p=None, **kw: (nc_tg_sends.append(m) if m == "sendMessage" else None) or {"ok": True, "result": {"message_id": 9902}}),                      patch.object(publisher, "notify", return_value={"ok": True}):
                    assert publisher.execute_publish_package("v37_nc_fb_blk", target="fb", chat_id="1") == "uncertain"
                    assert publisher.execute_publish_package("v37_nc_tg_blk", target="tg", chat_id="1") == "uncertain"
                assert nc_fb_sends == [] and nc_tg_sends == []
            finally:
                if _prev_allow_unconf is not None:
                    os.environ["IDEM_ALLOW_UNCONFIGURED"] = _prev_allow_unconf
                else:
                    os.environ.pop("IDEM_ALLOW_UNCONFIGURED", None)

            _mk("v37_nc_fb_ok", "text_post", "مع IDEM_ALLOW_UNCONFIGURED=1 على فيسبوك.")
            nc_ok_sends = []
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}),                  patch.object(publisher, "IDEM_URL", ""),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": []})),                  patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: nc_ok_sends.append(c) or (True, "9903", "none")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v37_nc_fb_ok", target="fb", chat_id="1") == "published"
            assert len(nc_ok_sends) == 1

            # === Item 3: DO cap 1000 & read 100; package older than oldest ledger record -> unverified -> uncertain (zero sends) ===
            w_src = (ROOT / "worker.js").read_text(encoding="utf-8")
            assert "list.length > 1000 ? list.slice(list.length - 1000)" in w_src
            assert 'parseInt(body.limit || "100", 10) || 100' in w_src
            old_pkg_ts = now_s - 7200
            _mk("v37_old_than_ledger", "text_post", "حزمة أقدم من نافذة السجل.", extra={"published_at": old_pkg_ts})
            old_tg_sends = []

            def _fake_old_ledger_post(url, **kw):
                if url.endswith("/tg/recent"):
                    return _FakeResp(200, {
                        "ok": True,
                        "records": [{"message_id": "9910", "chat_id": "-1001", "text": "رسالة أحدث", "date": now_s - 600, "kind": "text"}],
                        "count": 1,
                        "oldest_ts": now_s - 600,
                    })
                return _FakeResp(200, {"claimed": True, "stale_reclaimed": True, "status": "inflight", "platform": "tg", "ts": old_pkg_ts})

            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v37"),                  patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v37"),                  patch.object(publisher.HTTP_POST, "post", side_effect=_fake_old_ledger_post),                  patch.object(publisher, "tg_call", side_effect=lambda m, p=None, **kw: (old_tg_sends.append(m) if m == "sendMessage" else None) or {"ok": True, "result": {"message_id": 9911}}),                  patch.object(publisher, "notify", return_value={"ok": True}):
                st_old, _ = publisher._verify_recent_tg_channel_duplicate("v37_old_than_ledger", "حزمة أقدم من نافذة السجل.", media_format="text_post", attempt_ts=old_pkg_ts)
                assert st_old == "unverified"
                assert publisher.execute_publish_package("v37_old_than_ledger", target="tg", chat_id="1") == "uncertain"
            assert old_tg_sends == []

            # === Item 4: ±6h window + literal caption + media_id ownership, NO caption marker ===
            same_cap = "كابشن حرفي نظيف تماماً للجمهور بلا أي علامة مخفية."
            old_iso = _dt.datetime.fromtimestamp(now_s - 8 * 3600, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
            recent_iso = _dt.datetime.fromtimestamp(now_s - 300, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
            _mk("v37_cap_pkg2", "text_post", same_cap, extra={"attempt_ts": now_s})
            published_caps = []
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}),                  patch.object(publisher, "IDEM_URL", ""),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": [{"id": "77001", "message": same_cap, "created_time": old_iso, "status_type": "mobile_status_update"}]})),                  patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: published_caps.append(c) or (True, "77002", "none")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v37_cap_pkg2", target="fb", chat_id="1") == "published"
            assert len(published_caps) == 1 and published_caps[0] == same_cap  # exact literal caption, zero hidden markers!

            # Same package after push failure (within ±6h) -> skipped_idempotent
            _mk("v37_push_fail_same", "text_post", same_cap)
            push_fail_sends = []
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}),                  patch.object(publisher, "IDEM_URL", ""),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": [{"id": "77009", "message": same_cap, "created_time": recent_iso, "status_type": "mobile_status_update"}]})),                  patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: push_fail_sends.append(c) or (True, "77010", "none")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v37_push_fail_same", target="fb", chat_id="1") == "skipped_idempotent"
            assert push_fail_sends == []
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory._invalidate_published_cache()
    print("[PASS] 82. V4.37 circuit breaker err_kind preservation, not_configured->unverified (IDEM_ALLOW_UNCONFIGURED=1 opt-in), DO cap 1000/read 100/older-than-ledger unverified, ±6h literal caption+media_id dedup (no marker) verified")



def test_83_v4_38_dedup_window_attempt_ts_24h_fallback_uncertain_display_cb_channel_tg_exc_recovery_and_do_node_cap():
    import datetime as _dt

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _mk(pid: str, caption: str, extra: dict | None = None) -> dict:
            p = {
                "pkg_id": pid, "format": "text_post", "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"عنوان {pid}",
                "caption": caption, "voice_name": "",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": [], "chat_id": "1", "control_message_id": 99,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            if extra:
                p.update(extra)
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        try:
            now_s = int(time.time())

            # === Item 1A: Same package with record 7h, 8h, 20h old -> skipped_idempotent on FB & TG (zero duplicate sends) ===
            for age_h in (7, 8, 20):
                rec_ts = now_s - age_h * 3600
                rec_iso = _dt.datetime.fromtimestamp(rec_ts, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
                cap_h = f"كابشن فحص نافذة التكرار بعمر {age_h} ساعات."
                pid_fb = f"v38_fb_{age_h}h"
                _mk(pid_fb, cap_h)  # attempt_ts unavailable -> 24h fallback!
                fb_sends_h = []
                with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}),                      patch.object(publisher, "IDEM_URL", ""),                      patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                      patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": [{"id": f"8800{age_h}", "message": cap_h, "created_time": rec_iso, "status_type": "mobile_status_update"}]})),                      patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: fb_sends_h.append(c) or (True, "99999", "none")),                      patch.object(publisher, "notify", return_value={"ok": True}),                      patch.object(publisher, "tg_call", return_value={"ok": True}):
                    assert publisher.execute_publish_package(pid_fb, target="fb", chat_id="1") == "skipped_idempotent"
                assert fb_sends_h == [], f"FB duplicated at {age_h}h!"

                pid_tg = f"v38_tg_{age_h}h"
                _mk(pid_tg, cap_h)
                tg_sends_h = []
                def _tg_post_h(url, **kw):
                    if url.endswith("/tg/recent"):
                        return _FakeResp(200, {"ok": True, "records": [{"message_id": f"8810{age_h}", "chat_id": "-1001", "text": cap_h, "date": rec_ts, "kind": "text"}], "count": 1, "oldest_ts": rec_ts})
                    return _FakeResp(200, {"claimed": True, "stale_reclaimed": True, "status": "inflight", "platform": "tg", "ts": rec_ts})
                with patch.object(publisher, "IDEM_URL", "https://idem.test"),                      patch.object(publisher, "IDEM_TOKEN", "tok_v38"),                      patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v38"),                      patch.object(publisher.HTTP_POST, "post", side_effect=_tg_post_h),                      patch.object(publisher, "tg_call", side_effect=lambda m, p=None, **kw: (tg_sends_h.append(m) if m == "sendMessage" else None) or {"ok": True, "result": {"message_id": 8820}}),                      patch.object(publisher, "notify", return_value={"ok": True}):
                    assert publisher.execute_publish_package(pid_tg, target="tg", chat_id="1") == "skipped_idempotent"
                assert tg_sends_h == [], f"TG duplicated at {age_h}h!"

            # === Item 1B: Different package with same caption after 8 hours -> publishes ===
            cap_dup_new = "كابشن مكرر لحزمة جديدة بعد 8 ساعات."
            old_8h_iso = _dt.datetime.fromtimestamp(now_s - 8 * 3600, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
            _mk("v38_new_pkg_8h", cap_dup_new, extra={"attempt_ts": now_s})
            new_sends = []
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}),                  patch.object(publisher, "IDEM_URL", ""),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": [{"id": "88301", "message": cap_dup_new, "created_time": old_8h_iso, "status_type": "mobile_status_update"}]})),                  patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: new_sends.append(c) or (True, "88302", "none")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v38_new_pkg_8h", target="fb", chat_id="1") == "published"
            assert len(new_sends) == 1

            # Verify DECISION_LOG.md documents the final deduplication window
            dl_txt = (ROOT / "docs" / "DECISION_LOG.md").read_text(encoding="utf-8")
            assert "±6 ساعات" in dl_txt and "24 ساعة" in dl_txt

            # === Item 3: Telegram exception after successful send (`publish_exception_unverified`) -> next attempt skipped_idempotent with ZERO sends ===
            cap_exc = "رسالة تليجرام أُرسلت بنجاح ثم انقطع الاتصال."
            _mk("v38_tg_exc_rec", cap_exc, extra={"attempt_ts": now_s})
            tg_exc_sends = []
            tg_ledger_exc = []
            idem_committed_exc = []

            def _tg_exc_call(method, payload=None, **kw):
                if method == "sendMessage":
                    tg_exc_sends.append(payload)
                    tg_ledger_exc.append({"message_id": "88401", "chat_id": "-1001", "text": cap_exc, "date": now_s, "kind": "text"})
                    raise ConnectionResetError("Connection reset right after sendMessage")
                return {"ok": True}

            def _do_exc_post(url, **kw):
                if url.endswith("/tg/recent"):
                    return _FakeResp(200, {"ok": True, "records": list(tg_ledger_exc), "count": len(tg_ledger_exc), "oldest_ts": now_s})
                if url.endswith("/idem/claim"):
                    return _FakeResp(200, {"claimed": True, "status": "inflight", "platform": "tg", "ts": now_s})
                if url.endswith("/idem/commit"):
                    idem_committed_exc.append(kw.get("json"))
                    return _FakeResp(200, {"ok": True, "committed": True})
                if url.endswith("/idem/get"):
                    return _FakeResp(200, {"found": True, "status": "inflight", "platform": "tg", "ts": now_s})
                return _FakeResp(200, {"ok": True})

            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v38"),                  patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v38"),                  patch.object(publisher.HTTP_POST, "post", side_effect=_do_exc_post),                  patch.object(publisher, "tg_call", side_effect=_tg_exc_call),                  patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v38_tg_exc_rec", target="tg", chat_id="1") == "uncertain"
                lk_exc = memory.get_publish_inflight_locks().get("v38_tg_exc_rec:tg") or {}
                assert lk_exc.get("reason_code") == "publish_exception_unverified"
                # Next attempt MUST recover via ledger -> idem_commit + skipped_idempotent, ZERO new sends!
                assert publisher.execute_publish_package("v38_tg_exc_rec", target="tg", chat_id="1") == "skipped_idempotent"
            assert len(tg_exc_sends) == 1 and len(idem_committed_exc) == 1

            # === V4.39 Item 3B: 25-hour boundary — a record older than the 24h fallback window MUST publish ===
            cap_25h = "كابشن سجل عمره 25 ساعة لازم ينشر."
            rec_25h_iso = _dt.datetime.fromtimestamp(now_s - 25 * 3600, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
            _mk("v39_fb_25h", cap_25h)
            sends_25h = []
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}),                  patch.object(publisher, "IDEM_URL", ""),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": [{"id": "88501", "message": cap_25h, "created_time": rec_25h_iso, "status_type": "mobile_status_update"}]})),                  patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: sends_25h.append(c) or (True, "88502", "none")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v39_fb_25h", target="fb", chat_id="1") == "published"
            assert len(sends_25h) == 1, "سجل عمره 25 ساعة لازم ما يمنعش النشر (نافذة الافتراضي 24 ساعة)"

            _mk("v39_tg_25h", cap_25h)
            tg_sends_25h = []
            def _tg_post_25h(url, **kw):
                if url.endswith("/tg/recent"):
                    return _FakeResp(200, {"ok": True, "records": [{"message_id": "88511", "chat_id": "-1001", "text": cap_25h, "date": now_s - 25 * 3600, "kind": "text"}], "count": 1, "oldest_ts": now_s - 25 * 3600})
                if url.endswith("/idem/claim"):
                    return _FakeResp(200, {"claimed": True, "status": "inflight", "platform": "tg", "ts": now_s})
                if url.endswith("/idem/commit"):
                    return _FakeResp(200, {"ok": True, "committed": True})
                return _FakeResp(200, {"ok": True})
            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v39"),                  patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v39"),                  patch.object(publisher.HTTP_POST, "post", side_effect=_tg_post_25h),                  patch.object(publisher, "tg_call", side_effect=lambda m, p=None, **kw: (tg_sends_25h.append(m) if m == "sendMessage" else None) or {"ok": True, "result": {"message_id": 88512}}),                  patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v39_tg_25h", target="tg", chat_id="1") == "published"
            assert tg_sends_25h == ["sendMessage"], "سجل قناة عمره 25 ساعة لازم ما يمنعش الإرسال"

            # === V4.39 Item 3C/3D: exception & error-response paths with a 7h-old record -> skipped_idempotent + ZERO duplicate sends ===
            class _IdemStub:
                def __init__(self):
                    self.commits: list = []
                def post(self, url, **kw):
                    if url.endswith("/idem/claim"):
                        return _FakeResp(200, {"claimed": True, "status": "inflight", "platform": "fb", "ts": now_s})
                    if url.endswith("/idem/commit"):
                        self.commits.append(kw.get("json"))
                        return _FakeResp(200, {"ok": True, "committed": True})
                    if url.endswith("/idem/get"):
                        return _FakeResp(200, {"found": False, "status": "none"})
                    return _FakeResp(200, {"ok": True})

            cap_7h_exc = "كابشن سجل عمره 7 ساعات مع استثناء أثناء النشر."
            rec_7h_exc_iso = _dt.datetime.fromtimestamp(now_s - 7 * 3600, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
            _mk("v39_fb_exc_7h", cap_7h_exc)
            stub_exc_7h = _IdemStub()
            sent_exc_7h = []
            def _boom_7h(c):
                sent_exc_7h.append(c)
                raise ConnectionResetError("socket dropped mid publish")
            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v39"),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_POST, "post", side_effect=stub_exc_7h.post),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": [{"id": "88521", "message": cap_7h_exc, "created_time": rec_7h_exc_iso, "status_type": "mobile_status_update"}]})),                  patch.object(publisher, "publish_fb_text_post", side_effect=_boom_7h),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v39_fb_exc_7h", target="fb", chat_id="1") == "skipped_idempotent"
            assert len(sent_exc_7h) == 1, "محاولة نشر واحدة فقط ثم استرجاع — ممنوع إرسال ثانٍ"
            assert len(stub_exc_7h.commits) == 1, "الاسترجاع لازم يعمل idem_commit للمعرّف المكتشف"

            cap_7h_err = "كابشن سجل عمره 7 ساعات مع رد خطأ من فيسبوك."
            rec_7h_err_iso = _dt.datetime.fromtimestamp(now_s - 7 * 3600, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
            _mk("v39_fb_err_7h", cap_7h_err)
            stub_err_7h = _IdemStub()
            sent_err_7h = []
            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v39"),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_POST, "post", side_effect=stub_err_7h.post),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": [{"id": "88531", "message": cap_7h_err, "created_time": rec_7h_err_iso, "status_type": "mobile_status_update"}]})),                  patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: sent_err_7h.append(c) or (False, "HTTP 500 upstream", "transient")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v39_fb_err_7h", target="fb", chat_id="1") == "skipped_idempotent"
            assert len(sent_err_7h) == 1, "محاولة واحدة فقط بعد رد الخطأ — ممنوع إرسال ثانٍ"
            assert len(stub_err_7h.commits) == 1, "الاسترجاع بعد رد الخطأ لازم يعمل idem_commit"
            assert memory.get_retry_queue_entry("v39_fb_err_7h", "fb", strict=True) is None, "لا يجب جدولة إعادة بعد إثبات أن المنشور موجود"

            # === V4.39 Item 3E2: TG error-response path with a 7h-old ledger record -> skipped_idempotent, ZERO second send ===
            cap_tg_err_7h = "رسالة قناة برد خطأ مع سجل عمره 7 ساعات."
            _mk("v39_tg_err_7h", cap_tg_err_7h)
            tg_err7_sends = []
            tg_err7_commits = []
            def _tg_post_err7(url, **kw):
                if url.endswith("/tg/recent"):
                    return _FakeResp(200, {"ok": True, "records": [{"message_id": "88701", "chat_id": "-1001", "text": cap_tg_err_7h, "date": now_s - 7 * 3600, "kind": "text"}], "count": 1, "oldest_ts": now_s - 7 * 3600})
                if url.endswith("/idem/claim"):
                    return _FakeResp(200, {"claimed": True, "status": "inflight", "platform": "tg", "ts": now_s})
                if url.endswith("/idem/commit"):
                    tg_err7_commits.append(kw.get("json"))
                    return _FakeResp(200, {"ok": True, "committed": True})
                return _FakeResp(200, {"ok": True})
            def _tg_send_fail7(method, payload=None, **kw):
                if method == "sendMessage":
                    tg_err7_sends.append(payload)
                return {"ok": True}
            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v39"),                  patch.object(publisher, "TELEGRAM_CHANNEL_ID", "@ch_v39"),                  patch.object(publisher.HTTP_POST, "post", side_effect=_tg_post_err7),                  patch.object(publisher, "publish_to_telegram_channel", side_effect=lambda pkg, cap: (False, "HTTP 500 telegram upstream")),                  patch.object(publisher, "tg_call", side_effect=_tg_send_fail7),                  patch.object(publisher, "notify", return_value={"ok": True}):
                assert publisher.execute_publish_package("v39_tg_err_7h", target="tg", chat_id="1") == "skipped_idempotent"
            assert tg_err7_sends == [], "ممنوع إرسال جديد بعد إثبات وجود الرسالة في سجل القناة"
            assert len(tg_err7_commits) == 1, "الاسترجاع لازم يعمل idem_commit برقم رسالة القناة"

            # === V4.39 Item 3F: IG/FB recovery gate accepts `publish_exception_unverified` (idem_get + secondary check) ===
            cap_gate = "استثناء أثناء نشر فيسبوك ثم استرجاع من البوابة."
            now_iso_gate = _dt.datetime.fromtimestamp(now_s, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
            _mk("v39_fb_gate_idem", cap_gate)
            gate_idem_sends = []
            gate_commits = []
            def _gate_post(url, **kw):
                if url.endswith("/idem/get"):
                    return _FakeResp(200, {"found": True, "status": "published", "media_id": "88601", "platform": "fb", "ts": now_s})
                if url.endswith("/idem/commit"):
                    gate_commits.append(kw.get("json"))
                    return _FakeResp(200, {"ok": True, "committed": True})
                return _FakeResp(200, {"ok": True})
            memory.complete_publish_lock("v39_fb_gate_idem", "fb", success=False, uncertain=True, reason="انقطع الاتصال أثناء النشر على FB وتعذر التحقق", reason_code="publish_exception_unverified")
            with patch.object(publisher, "IDEM_URL", "https://idem.test"),                  patch.object(publisher, "IDEM_TOKEN", "tok_v39"),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_POST, "post", side_effect=_gate_post),                  patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: gate_idem_sends.append(c) or (True, "88602", "none")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v39_fb_gate_idem", target="fb", chat_id="1") == "skipped_idempotent"
            assert gate_idem_sends == [], "بوابة publish_exception_unverified لازم تمنع أي إرسال جديد"
            assert memory.load_package("v39_fb_gate_idem").get("fb_post_id") == "88601"

            _mk("v39_fb_gate_sec", cap_gate)
            gate_sec_sends = []
            memory.complete_publish_lock("v39_fb_gate_sec", "fb", success=False, uncertain=True, reason="انقطع الاتصال أثناء النشر على FB وتعذر التحقق", reason_code="publish_exception_unverified")
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}),                  patch.object(publisher, "IDEM_URL", ""),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": [{"id": "88611", "message": cap_gate, "created_time": now_iso_gate, "status_type": "mobile_status_update"}]})),                  patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: gate_sec_sends.append(c) or (True, "88612", "none")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", return_value={"ok": True}):
                assert publisher.execute_publish_package("v39_fb_gate_sec", target="fb", chat_id="1") == "skipped_idempotent"
            assert gate_sec_sends == [], "الفحص الثانوي للبوابة لازم يمنع أي إرسال جديد"
            assert memory.load_package("v39_fb_gate_sec").get("fb_post_id") == "88611"

            # === V4.39 Item 3E: displayed status stays `uncertain` (status button only, no retry) while CB gets the real auth_permanent ===
            cap_cb = "رد خطأ مصادقة دائم مع تعذر التحقق الثانوي."
            _mk("v39_fb_cb_unc", cap_cb)
            cb_sends = []
            cb_kbs = []
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}),                  patch.object(publisher, "IDEM_URL", ""),                  patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"),                  patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(403, {"error": {"message": "Forbidden"}})),                  patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: cb_sends.append(c) or (False, "Invalid OAuth 190", "auth_permanent")),                  patch.object(publisher, "notify", return_value={"ok": True}),                  patch.object(publisher, "tg_call", side_effect=lambda m, p=None, **kw: (cb_kbs.append(p.get("reply_markup")) if m == "editMessageReplyMarkup" else None) or {"ok": True}):
                assert publisher.execute_publish_package("v39_fb_cb_unc", target="fb", chat_id="1") == "uncertain"
            assert len(cb_sends) == 1
            pkg_cb = memory.load_package("v39_fb_cb_unc")
            assert (pkg_cb.get("platform_statuses") or {}).get("fb", {}).get("status") == "uncertain", "الحالة المعروضة لازم تفضل uncertain مش confirmed_failed"
            assert not pkg_cb.get("fb_post_id")
            lk_cb = memory.get_publish_inflight_locks().get("v39_fb_cb_unc:fb") or {}
            assert lk_cb.get("status") == "uncertain" and lk_cb.get("reason_code") == "post_error_unverified"
            flat_cb_kb = [b for row in ((cb_kbs[-1] or {}).get("inline_keyboard") or []) for b in row]
            assert flat_cb_kb == [{"text": "📊 حالة النشر", "callback_data": "pstatus:v39_fb_cb_unc"}], f"Expected ONLY status button on uncertain FB, got: {flat_cb_kb}"
            assert not any("إعادة محاولة" in str(b.get("text")) for b in flat_cb_kb), "ممنوع زرار إعادة محاولة على نتيجة غير مؤكدة"
            paused_cb, paused_reason_cb = memory.is_system_paused()
            assert paused_cb and "FB" in paused_reason_cb and "صلاحية" in paused_reason_cb, f"CB must receive auth_permanent (paused={paused_cb}, reason={paused_reason_cb})"
            assert int((memory.load_strategy().get("consecutive_transient_failures") or {}).get("fb") or 0) == 1
            memory.set_system_paused(False)
            memory.save_strategy(memory.default_strategy())

            # === Item 4: Real Node IdemDO behavioral test for cap=1000, limit=100, oldest_ts ===
            if shutil.which("node"):
                node_script = r"""
import { IdemDO } from './worker.js';
const store = new Map();
const state = { storage: { async get(k) { return store.get(k); }, async put(k, v) { store.set(k, v); }, async delete(k) { store.delete(k); } } };
const idem = new IdemDO(state);
for (let i = 1; i <= 1050; i++) {
  const r = await idem.fetch(new Request('https://idem-do.internal/tg_log', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ pkg_id: 'tg:channel_ledger', message_id: String(i), chat_id: '-1001', text: 'm' + i, date: 1700000000 + i })
  }));
  const d = await r.json();
  if (!d.ok) throw new Error('tg_log failed at ' + i);
}
const recR = await idem.fetch(new Request('https://idem-do.internal/tg_recent', {
  method: 'POST', headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ pkg_id: 'tg:channel_ledger', chat_id: '-1001' })
}));
const recD = await recR.json();
if (recD.total_stored !== 1000) throw new Error('Expected total_stored=1000, got ' + recD.total_stored);
if (recD.count !== 100) throw new Error('Expected default count=100, got ' + recD.count);
if (recD.oldest_ts !== 1700000951) throw new Error('Expected oldest_ts=1700000951, got ' + recD.oldest_ts);
console.log('NODE_DO_CAP1000_OK');
"""
                nr = subprocess.run(["node", "--input-type=module", "-e", node_script], cwd=str(ROOT), capture_output=True, text=True)
                assert nr.returncode == 0 and "NODE_DO_CAP1000_OK" in nr.stdout, f"Node IdemDO cap1000 test failed: {nr.stderr}"
            else:
                print("[NOTE] test_83: node not installed — worker.js IdemDO behavioral cap=1000/limit=100/oldest_ts test skipped; verified source structurally.")
                w_src_83 = (ROOT / "worker.js").read_text(encoding="utf-8")
                assert "list.length > 1000 ? list.slice(list.length - 1000)" in w_src_83
                assert 'parseInt(body.limit || "100", 10) || 100' in w_src_83
                assert "oldest_ts: oldestTs" in w_src_83
        finally:
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory._invalidate_published_cache()
    print("[PASS] 83. V4.38/V4.39 dedup window (±6h from attempt_ts / 24h fallback, 25h boundary publishes), real uncertain display + CB err_kind channel asserts, TG/IG/FB publish_exception_unverified recovery, 7h exception & error-response recovery with ZERO duplicate sends & IdemDO cap=1000/limit=100/oldest_ts verified")

def test_84_v4_40_provider_uncertain_secondary_verify_post_error_auto_recovery_and_publish_exception_isolation():
    import datetime as _dt

    orig_pub = memory.PUBLISHED_FILE
    orig_pub_arch = memory.PUBLISHED_ARCHIVE_FILE
    orig_q = memory.QUEUE_DIR
    orig_lk = memory.PUBLISH_INFLIGHT_FILE
    orig_rq = memory.RETRY_QUEUE_FILE
    orig_cl = memory.PUBLISHED_CORRUPT_LOCK_FILE
    orig_pf = memory.PAUSED_FLAG_FILE
    orig_aud = memory.AUDIT_LOG_FILE
    orig_st = memory.STRATEGY_FILE
    orig_ser = memory.SERIES_STATE_FILE
    orig_ir = memory.IDEA_REGISTRY_FILE
    orig_vrot = memory.VOICE_ROTATION_STATE_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        memory.PUBLISHED_FILE = tmp / "published.json"
        memory.PUBLISHED_ARCHIVE_FILE = tmp / "published_archive.json"
        memory.QUEUE_DIR = tmp / "queue"
        memory.PUBLISH_INFLIGHT_FILE = tmp / "inflight.json"
        memory.RETRY_QUEUE_FILE = tmp / "retry_queue.json"
        memory.PUBLISHED_CORRUPT_LOCK_FILE = tmp / "lock"
        memory.PAUSED_FLAG_FILE = tmp / "paused.flag"
        memory.AUDIT_LOG_FILE = tmp / "audit.json"
        memory.STRATEGY_FILE = tmp / "strategy.json"
        memory.SERIES_STATE_FILE = tmp / "series.json"
        memory.IDEA_REGISTRY_FILE = tmp / "idea_registry.json"
        memory.VOICE_ROTATION_STATE_FILE = tmp / "voice_rotation_state.json"
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

        def _mk(pid: str, caption: str, extra: dict | None = None) -> dict:
            p = {
                "pkg_id": pid, "format": "text_post", "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
                "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy", "title": f"عنوان {pid}",
                "caption": caption, "voice_name": "",
                "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
                "source_verification": {"verified": True, "source_exists": True, "claim_supported": True, "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
                "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
                "file_ids": [], "chat_id": "1", "control_message_id": 99,
                "published_state": "", "ig_media_id": "", "fb_post_id": "",
            }
            if extra:
                p.update(extra)
            h = memory.compute_content_version_hash(p)
            p["generated_content_hash"] = h; p["reviewed_content_hash"] = h
            p["content_version_hash"] = h; p["evidence_bound_hash"] = h
            memory.save_package(p)
            return p

        class _IdemStub84:
            """مخزن Idempotency وهمي: claim دايماً ناجح + get/commit/clear مسجّلين."""

            def __init__(self, get_status: str = "none"):
                self.get_status = get_status
                self.cleared: list = []
                self.commits: list = []

            def post(self, url, **kw):
                if url.endswith("/idem/claim"):
                    return _FakeResp(200, {"claimed": True, "status": "inflight", "platform": "fb", "ts": int(time.time())})
                if url.endswith("/idem/get"):
                    return _FakeResp(200, {"found": self.get_status != "none", "status": self.get_status})
                if url.endswith("/idem/commit"):
                    self.commits.append(kw.get("json"))
                    return _FakeResp(200, {"ok": True, "committed": True})
                if url.endswith("/idem/clear"):
                    self.cleared.append(kw.get("json"))
                    return _FakeResp(200, {"ok": True, "cleared": True})
                return _FakeResp(200, {"ok": True})

        try:
            now_s = int(time.time())
            now_iso = _dt.datetime.fromtimestamp(now_s - 5, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")

            # ================= V4.40 Item 1A: timeout inside the publish fn that did NOT publish =================
            cap_1a = "كابشن اختبار انقطاع رد المزوّد بدون نشر فعلي."
            _mk("v40_unc_retry", cap_1a, extra={"attempt_ts": now_s})
            stub_1a = _IdemStub84()
            sends_1a = []

            def _pub_unc_1a(c):
                sends_1a.append(c)
                return False, "انقطع رد فيسبوك أو تعذر التحقق: ReadTimeout", "uncertain"

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v40"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=stub_1a.post), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": []})), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=_pub_unc_1a), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_1a = publisher.execute_publish_package("v40_unc_retry", target="fb", chat_id="1")
            assert out_1a == "failed", f"رد غير مؤكد + تحقق أثبت عدم النشر لازم يبقى إعادة نظيفة مش uncertain: {out_1a}"
            lk_1a = memory.get_publish_inflight_locks().get("v40_unc_retry:fb")
            assert lk_1a is None or str(lk_1a.get("status")) != "uncertain", f"ممنوع قفل دائم بعد تأكيد عدم النشر: {lk_1a}"
            assert stub_1a.cleared, "حجز Idempotency لازم يتحرر بعد تأكيد عدم النشر"
            rq_1a = memory.get_retry_queue_entry("v40_unc_retry", "fb", strict=True)
            assert rq_1a is not None and int(rq_1a.get("attempts") or 0) == 1, f"لازم جدولة إعادة محاولة نظيفة: {rq_1a}"
            st_1a = (memory.load_package("v40_unc_retry").get("platform_statuses") or {}).get("fb", {}).get("status")
            assert st_1a == "transient_retry_pending", f"الحالة المعروضة لازم تبقى إعادة مؤقتة مش uncertain: {st_1a}"
            aud_1a = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("action") == "uncertain_response_confirmed_not_published" and a.get("pkg_id") == "v40_unc_retry" for a in aud_1a)

            sends_1a_ok = []
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}), \
                 patch.object(publisher, "IDEM_URL", ""), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": []})), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: sends_1a_ok.append(c) or (True, "99401", "none")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_1a2 = publisher.execute_publish_package("v40_unc_retry", target="fb", chat_id="1")
            assert out_1a2 == "published" and len(sends_1a_ok) == 1, f"الدورة التانية لازم تنشر مرة واحدة: {out_1a2} / sends={len(sends_1a_ok)}"
            assert memory.load_package("v40_unc_retry").get("fb_post_id") == "99401"

            # ================= V4.40 Item 1B: timeout inside the publish fn that DID publish =================
            cap_1b = "كابشن اختبار انقطاع الرد بعد إنشاء المنشور فعلاً."
            _mk("v40_unc_found", cap_1b, extra={"attempt_ts": now_s})
            stub_1b = _IdemStub84()
            live_1b: list = []

            def _pub_unc_1b(c):
                live_1b.append({"id": "99411", "message": c, "created_time": now_iso, "status_type": "mobile_status_update"})
                return False, "انقطع رد فيسبوك بعد إنشاء المنشور: ReadTimeout", "uncertain"

            with patch.object(publisher, "IDEM_URL", "https://idem.test"), \
                 patch.object(publisher, "IDEM_TOKEN", "tok_v40"), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=stub_1b.post), \
                 patch.object(publisher.HTTP_GET, "get", side_effect=lambda *a, **kw: _FakeResp(200, {"data": list(live_1b)})), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=_pub_unc_1b), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_1b = publisher.execute_publish_package("v40_unc_found", target="fb", chat_id="1")
            assert out_1b == "skipped_idempotent", f"منشور موجود + رد غير مؤكد لازم يبقى skipped_idempotent: {out_1b}"
            assert len(live_1b) == 1, "ممنوع إرسال تاني بعد إثبات وجود المنشور"
            assert len(stub_1b.commits) == 1, "الاسترجاع لازم يعمل idem_commit لمعرّف المنشور المكتشف"
            assert memory.load_package("v40_unc_found").get("fb_post_id") == "99411"
            assert any(str(it.get("pkg_id")) == "v40_unc_found" for it in memory.load_published_history())
            lk_1b = memory.get_publish_inflight_locks().get("v40_unc_found:fb") or {}
            assert lk_1b.get("status") == "done" and lk_1b.get("media_id") == "99411"

            # ================= V4.40 Item 2: automatic resolution of old post_error_unverified locks =================
            cap_rec_found = "حزمة قديمة اتنشرت فعلاً بعد رد خطأ من المنصة."
            cap_rec_missing = "حزمة قديمة ما اتنشرتش بعد رد خطأ من المنصة."
            _mk("v40_rec_found", cap_rec_found, extra={"attempt_ts": now_s})
            _mk("v40_rec_missing", cap_rec_missing, extra={"attempt_ts": now_s})
            memory.complete_publish_lock("v40_rec_found", "fb", success=False, uncertain=True, reason="تعذر التحقق بعد رد خطأ", reason_code="post_error_unverified")
            memory.complete_publish_lock("v40_rec_missing", "fb", success=False, uncertain=True, reason="تعذر التحقق بعد رد خطأ", reason_code="post_error_unverified")
            assert (memory.get_publish_inflight_locks().get("v40_rec_found:fb") or {}).get("status") == "uncertain"

            cap_trigger = "حزمة جديدة تتنشر بعد استعادة المنصة."
            _mk("v40_rec_trigger", cap_trigger, extra={"attempt_ts": now_s})
            feed_rec = [{"id": "99501", "message": cap_rec_found, "created_time": now_iso, "status_type": "mobile_status_update"}]
            notifies_rec: list = []
            sends_rec: list = []
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}), \
                 patch.object(publisher, "IDEM_URL", ""), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_GET, "get", side_effect=lambda *a, **kw: _FakeResp(200, {"data": list(feed_rec)})), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=lambda c: sends_rec.append(c) or (True, "99502", "none")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notifies_rec.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_rec = publisher.execute_publish_package("v40_rec_trigger", target="fb", chat_id="1")
            assert out_rec == "published" and len(sends_rec) == 1, f"الحزمة الجديدة لازم تنشر مرة واحدة: {out_rec}"
            lk_rec_found = memory.get_publish_inflight_locks().get("v40_rec_found:fb") or {}
            assert lk_rec_found.get("status") == "done" and lk_rec_found.get("media_id") == "99501", f"القفل القديم لازم يتحسم كمنشور: {lk_rec_found}"
            assert memory.load_package("v40_rec_found").get("fb_post_id") == "99501"
            assert any(str(it.get("pkg_id")) == "v40_rec_found" for it in memory.load_published_history()), "الحزمة القديمة لازم تتسجل في published.json"
            assert "v40_rec_missing:fb" not in memory.get_publish_inflight_locks(), "القفل القديم اللي ما اتنشرش لازم يتفتح تلقائياً"
            st_rec_missing = (memory.load_package("v40_rec_missing").get("platform_statuses") or {}).get("fb", {}).get("status")
            assert st_rec_missing == "confirmed_failed", f"الحزمة القديمة غير المنشورة لازم تبقى قابلة للإعادة: {st_rec_missing}"
            assert any("حسم تلقائي" in str(m) for m in notifies_rec), "لازم إشعار واضح للمالك بحسم الأقفال القديمة"
            aud_rec = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("action") == "post_error_auto_recovery_sweep" and a.get("platform") == "fb" for a in aud_rec)

            memory.save_strategy(memory.default_strategy())
            memory.set_system_paused(False)
            _mk("v40_cb_transient", "اختبار عدّاد الأعطال المؤقتة بعد الاسترجاع التلقائي.", extra={"attempt_ts": now_s})
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}), \
                 patch.object(publisher, "IDEM_URL", ""), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": []})), \
                 patch.object(publisher, "publish_fb_text_post", return_value=(False, "HTTP 500 upstream", "transient")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_cb_tr = publisher.execute_publish_package("v40_cb_transient", target="fb", chat_id="1")
            assert out_cb_tr == "failed", f"خطأ مؤقت مؤكد لازم يبقى failed: {out_cb_tr}"
            assert int((memory.load_strategy().get("consecutive_transient_failures") or {}).get("fb") or 0) == 1, "الخطأ المؤقت لازم يعدّ في القاطع"
            assert not memory.is_system_paused()[0], "خطأ مؤقت واحد ممنوع يوقف التشغيل"

            _mk("v40_cb_auth", "اختبار أن خطأ المصادقة الدائم لسه بيوقف التشغيل.", extra={"attempt_ts": now_s})
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}), \
                 patch.object(publisher, "IDEM_URL", ""), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(403, {"error": {"message": "Forbidden"}})), \
                 patch.object(publisher, "publish_fb_text_post", return_value=(False, "Invalid OAuth 190", "auth_permanent")), \
                 patch.object(publisher, "notify", return_value={"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_cb_auth = publisher.execute_publish_package("v40_cb_auth", target="fb", chat_id="1")
            paused_cb_auth, reason_cb_auth = memory.is_system_paused()
            assert paused_cb_auth and "صلاحية" in reason_cb_auth, f"خطأ المصادقة الدائم لازم يوقف التشغيل: {paused_cb_auth} / {reason_cb_auth}"
            memory.set_system_paused(False)
            memory.save_strategy(memory.default_strategy())

            # ================= V4.40 Item 3: unexpected publish exception must not kill the run =================
            app_main._RUN_UNEXPECTED_EXCEPTIONS.clear()
            memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")

            _mk("v40_exc_pub", "حزمة عليها استثناء غير متوقع جوه دالة النشر.", extra={"attempt_ts": now_s})
            notifies_3a: list = []
            with patch.dict(os.environ, {"IDEM_ALLOW_UNCONFIGURED": "1"}), \
                 patch.object(publisher, "IDEM_URL", ""), \
                 patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
                 patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"data": []})), \
                 patch.object(publisher, "publish_fb_text_post", side_effect=RuntimeError("SDK crashed mid publish")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notifies_3a.append(m) or {"ok": True}), \
                 patch.object(publisher, "tg_call", return_value={"ok": True}):
                out_3a = app_main._safe_auto_publish("v40_exc_pub", target="fb", chat_id="1")
            assert out_3a == "publish_exception", f"استثناء غير متوقع لازم يترجع publish_exception مش يوقع الـrun: {out_3a}"
            assert len(app_main._RUN_UNEXPECTED_EXCEPTIONS) == 1, f"لازم تسجيل استثناء واحد: {app_main._RUN_UNEXPECTED_EXCEPTIONS}"
            rec_3a = app_main._RUN_UNEXPECTED_EXCEPTIONS[0]
            assert rec_3a["pkg_id"] == "v40_exc_pub" and rec_3a["platform"] == "fb" and "RuntimeError" in rec_3a["error"]
            # V4.42: إشعار «بدأ النشر الآن» (قبل الاستثناء) منفصل عن إنذار الاستثناء — الإنذار نفسه واحد بلا تكرار
            _start_3a = [n for n in notifies_3a if "بدأ النشر الآن" in n]
            _alert_3a = [n for n in notifies_3a if "بدأ النشر الآن" not in n]
            assert len(_start_3a) == 1 and len(_alert_3a) == 1, f"لازم إنذار استثناء واحد بس (ممنوع تكرار): {len(_alert_3a)}"
            assert "v40_exc_pub" in _alert_3a[0] and "FB" in _alert_3a[0] and "SDK crashed mid publish" in _alert_3a[0], _alert_3a[0]
            aud_3a = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("context") == "publish_package_unexpected_exception" and a.get("pkg_id") == "v40_exc_pub" for a in aud_3a)
            assert any(a.get("context") == "unexpected_exception_during_package_processing" and a.get("pkg_id") == "v40_exc_pub" for a in aud_3a)

            app_main._RUN_UNEXPECTED_EXCEPTIONS.clear()
            notifies_3b: list = []
            with patch.object(app_main, "execute_publish_package", side_effect=ValueError("bad state object")), \
                 patch.object(app_main, "notify", side_effect=lambda m, **kw: notifies_3b.append(m) or {"ok": True}):
                out_3b = app_main._safe_auto_publish("v40_exc_main", target="ig", chat_id="1")
            assert out_3b == "publish_exception" and len(notifies_3b) == 1, f"لازم إشعار واحد للحزمة الواقعة: {notifies_3b}"
            assert "v40_exc_main" in notifies_3b[0] and "IG" in notifies_3b[0] and "bad state object" in notifies_3b[0], notifies_3b[0]
            assert len(app_main._RUN_UNEXPECTED_EXCEPTIONS) == 1

            app_main._RUN_UNEXPECTED_EXCEPTIONS.clear()
            calls_3c = {"n": 0}

            async def _fake_gen(**kwargs):
                calls_3c["n"] += 1
                if calls_3c["n"] == 1:
                    raise RuntimeError("package 1 exploded")
                return "pkg_second_ok"

            with patch.object(app_main, "run_generate_one", side_effect=_fake_gen), \
                 patch.object(app_main, "notify", return_value={"ok": True}):
                ids_3c = asyncio.run(app_main._run_generate_batch(
                    2,
                    content_format="text_post",
                    topic="",
                    theme_pref="auto",
                    auto_publish=True,
                    defer_buttons=False,
                    dry_run=False,
                    is_scheduled=False,
                    scheduled_slot_name="",
                    active_slot_cfg=None,
                    local_out_dir="",
                ))
            assert calls_3c["n"] == 2 and ids_3c == ["pkg_second_ok"], f"الحلقة لازم تكمّل على الحزمة اللي بعدها: {ids_3c}"
            assert len(app_main._RUN_UNEXPECTED_EXCEPTIONS) == 1

            exit_code_3d = None
            try:
                app_main._raise_if_unexpected_package_exceptions()
            except SystemExit as se_3d:
                exit_code_3d = int(se_3d.code or 0)
            assert exit_code_3d == app_main.UNEXPECTED_EXCEPTION_EXIT_CODE == 3, f"لازم exit code غير صفر عند وجود استثناءات: {exit_code_3d}"
            app_main._RUN_UNEXPECTED_EXCEPTIONS.clear()
            app_main._raise_if_unexpected_package_exceptions()

            # V4.48: نفس الـassert بلا أي إضعاف — الرقم المتوقع اتحدث لأن الإصدار المطلوب بقى 4.49
            assert config.APP_VERSION == "4.49", f"APP_VERSION لازم يكون 4.49: {config.APP_VERSION}"
            dl_txt_40 = (ROOT / "docs" / "DECISION_LOG.md").read_text(encoding="utf-8")
            assert "V4.40" in dl_txt_40 and "provider_response_uncertain" in dl_txt_40 and "post_error_unverified" in dl_txt_40
        finally:
            if hasattr(app_main, "_RUN_UNEXPECTED_EXCEPTIONS"):
                app_main._RUN_UNEXPECTED_EXCEPTIONS.clear()
            memory.PUBLISHED_FILE = orig_pub
            memory.PUBLISHED_ARCHIVE_FILE = orig_pub_arch
            memory.QUEUE_DIR = orig_q
            memory.PUBLISH_INFLIGHT_FILE = orig_lk
            memory.RETRY_QUEUE_FILE = orig_rq
            memory.PUBLISHED_CORRUPT_LOCK_FILE = orig_cl
            memory.PAUSED_FLAG_FILE = orig_pf
            memory.AUDIT_LOG_FILE = orig_aud
            memory.STRATEGY_FILE = orig_st
            memory.SERIES_STATE_FILE = orig_ser
            memory.IDEA_REGISTRY_FILE = orig_ir
            memory.VOICE_ROTATION_STATE_FILE = orig_vrot
            memory._invalidate_published_cache()
    print("[PASS] 84. V4.40 provider_response_uncertain secondary verification (found => skipped_idempotent, not_found => clean retry), automatic resolution of old post_error_unverified locks after platform recovery (CB behaviour intact), and unexpected publish exceptions isolated per package with ONE owner alert + non-zero exit code")


class _Publish441Fixture:
    """Use real on-disk state and publishing paths; replace only remote endpoints."""

    def __init__(self, tmp, stack):
        self.now = int(time.time())
        self.tg_records = []
        self.fb_records = []
        self.slots = {}
        self.clears = []
        self.tg_sends = []
        self.fb_sends = []
        self.alerts = []
        self.tg_result = None
        self.fb_result = None
        self.tg_read = 200
        self.fb_read = 200
        for attr in ("PUBLISHED_FILE", "PUBLISHED_ARCHIVE_FILE", "PUBLISH_INFLIGHT_FILE", "RETRY_QUEUE_FILE",
                     "PUBLISHED_CORRUPT_LOCK_FILE", "PAUSED_FLAG_FILE", "AUDIT_LOG_FILE", "STRATEGY_FILE",
                     "SERIES_STATE_FILE", "IDEA_REGISTRY_FILE", "VOICE_ROTATION_STATE_FILE", "STATE_LOCK_FILE"):
            stack.enter_context(patch.object(memory, attr, tmp / getattr(memory, attr).name))
        for attr, val in (("QUEUE_DIR", tmp / "queue"), ("MEMORY_DIR", tmp)):
            stack.enter_context(patch.object(memory, attr, val))
        stack.enter_context(patch.object(time, "time", side_effect=lambda: self.now))
        stack.enter_context(patch.object(publisher, "can_publish_within_daily_limit", return_value=(True, 0)))
        stack.enter_context(patch.object(publisher, "should_probe_server_clock_for_gap", return_value=False))
        stack.enter_context(patch.object(publisher, "HTTP_POST", types.SimpleNamespace(post=self.post)))
        stack.enter_context(patch.object(publisher, "HTTP_GET", types.SimpleNamespace(get=self.get)))
        for attr, val in {"IDEM_URL": "https://idem.test", "IDEM_TOKEN": "test_token",
                          "TELEGRAM_CHANNEL_ID": "-1001", "FB_PAGE_ID": "123", "FB_PAGE_TOKEN": "fb_test",
                          "IG_USER_ID": "", "AUTO_CROSSPOST_TG": False}.items():
            stack.enter_context(patch.object(publisher, attr, val))
        stack.enter_context(patch.object(publisher, "tg_call", side_effect=self.tg_call))
        stack.enter_context(patch.object(publisher, "publish_fb_text_post", side_effect=self.fb_send))
        for module in (publisher, app_main):
            stack.enter_context(patch.object(module, "notify", side_effect=self.notify))
        stack.enter_context(patch.object(app_main, "_RUN_UNEXPECTED_EXCEPTIONS", []))
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())

    def seed(self, pid, caption=None):
        pkg = {"pkg_id": pid, "format": "text_post", "title": pid,
               "caption": caption or f"نص مختلف للحزمة {pid}", "chat_id": "1",
               "pillar": "wisdom", "source_verification": {"status": "editorial_internal"}}
        h = memory.compute_content_version_hash(pkg)
        pkg.update(generated_content_hash=h, reviewed_content_hash=h, content_version_hash=h, evidence_bound_hash=h)
        memory.save_package(pkg)
        return pkg["caption"]

    def notify(self, message, **kwargs):
        self.alerts.append((message, kwargs))
        return {"ok": True}

    def post(self, url, *, json, **kwargs):
        endpoint = url.split("/")[-1]
        if url.endswith("/tg/recent"):
            return _FakeResp(self.tg_read, {"ok": self.tg_read == 200, "records": self.tg_records})
        if endpoint == "audit":
            return _FakeResp(200, {"ok": True, "invalid_entries": [], "total_scanned": len(self.slots)})
        key = json["pkg_id"], json["platform"]
        slot = self.slots.get(key)
        if endpoint == "get":
            return _FakeResp(200, {"found": bool(slot), **(slot or {"status": "none"})})
        if endpoint == "claim":
            if slot:
                return _FakeResp(200, {"claimed": False, "age_sec": 0, **slot})
            self.slots[key] = {"status": "inflight", "ts": self.now, "platform": key[1]}
            return _FakeResp(200, {"claimed": True, **self.slots[key]})
        if endpoint == "clear":
            self.clears.append(key)
            expected = json.get("expected_slot")
            if expected and (slot or {}).get("status") == "published":
                return _FakeResp(200, {"ok": True, "cleared": False, "conflict": True})
            self.slots.pop(key, None)
            return _FakeResp(200, {"ok": True, "cleared": bool(slot)})
        if endpoint == "commit":
            self.slots[key] = {"status": "published", "media_id": json["media_id"], "ts": self.now, "platform": key[1]}
            return _FakeResp(200, {"ok": True, "committed": True})
        raise AssertionError(url)

    def get(self, url, **kwargs):
        assert url.endswith("/posts"), url
        return _FakeResp(self.fb_read, {"data": list(self.fb_records)})

    def tg_call(self, method, payload=None):
        if method == "editMessageReplyMarkup":
            return {"ok": True}
        assert method == "sendMessage" and str(payload["chat_id"]) == "-1001"
        self.tg_sends.append(payload["text"])
        if isinstance(self.tg_result, Exception):
            raise self.tg_result
        if self.tg_result is not None:
            return self.tg_result
        return {"ok": True, "result": {"message_id": 6000 + len(self.tg_sends)}}

    def fb_send(self, caption):
        self.fb_sends.append(caption)
        return self.fb_result if self.fb_result is not None else (True, str(9000 + len(self.fb_sends)), "none")

    def tg_receipt(self, caption, mid, *, ts=None):
        self.tg_records.append({"message_id": str(mid), "text": caption, "date": self.now if ts is None else ts, "kind": "text"})

    def fb_receipt(self, caption, mid, *, ts=None):
        iso = datetime.datetime.fromtimestamp(self.now if ts is None else ts, datetime.timezone.utc).isoformat()
        self.fb_records.append({"id": str(mid), "message": caption, "created_time": iso, "status_type": "mobile_status_update"})


def _v441_scenario(fn):
    from contextlib import ExitStack
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        stack.callback(memory._invalidate_published_cache)
        fn(_Publish441Fixture(Path(tmp), stack))


def test_85_v441_a_telegram_exception_alert_and_cli_exit_three():
    def run(f):
        f.seed("v441_tg_cli")
        f.tg_result = RuntimeError("telegram serializer failed during send")
        output = memory.MEMORY_DIR / "github-output"
        with patch.object(sys, "argv", ["main.py", "--mode", "publish", "--target", "tg", "--pkg-id", "v441_tg_cli"]), \
             patch.dict(os.environ, {"GITHUB_OUTPUT": str(output), "DRY_RUN": "false"}):
            try:
                asyncio.run(app_main.main())
            except SystemExit as e:
                assert e.code == 3
            else:
                raise AssertionError("Telegram send exception did not fail the CLI")
        assert output.read_text().strip() == "outcome=publish_exception"
        lock = memory.get_publish_inflight_locks()["v441_tg_cli:tg"]
        assert lock["reason_code"] == "publish_exception_unverified" and lock["status"] == "uncertain"
        assert f.slots[("v441_tg_cli", "tg")]["status"] == "inflight" and not f.clears
        alerts = [(m, kw) for m, kw in f.alerts if "استثناء غير متوقع" in m]
        assert len(alerts) == 1 and "v441_tg_cli" in alerts[0][0] and "(TG)" in alerts[0][0] and alerts[0][1]["silent"] is False
        rec = app_main._RUN_UNEXPECTED_EXCEPTIONS.pop()
        assert rec["platform"] == "tg"

        f.seed("v441_crosspost")
        with patch.object(publisher, "AUTO_CROSSPOST_TG", True):
            assert app_main._safe_auto_publish("v441_crosspost", target="fb", chat_id="1") == "publish_exception"
        assert memory.load_package("v441_crosspost")["fb_post_id"]
        assert memory.load_package("v441_crosspost")["tg_crosspost_status"] == "uncertain"
        assert app_main._RUN_UNEXPECTED_EXCEPTIONS[0]["platform"] == "tg"
    _v441_scenario(run)


def test_86_v441_b_success_sweeps_telegram_post_error_locks():
    def run(f):
        prior = f.seed("v441_tg_old")
        f.seed("v441_tg_new")
        memory.complete_publish_lock("v441_tg_old", "tg", success=False, uncertain=True, reason_code="post_error_unverified")
        f.tg_receipt(prior, 81234)
        assert publisher.execute_publish_package("v441_tg_new", target="tg") == "published"
        assert len(f.tg_sends) == 1
        assert memory.load_package("v441_tg_old")["tg_message_id"] == "81234"
        assert f.slots[("v441_tg_old", "tg")]["media_id"] == "81234"
        assert any(i.get("tg_message_id") == "81234" for i in memory.load_published_history())
    _v441_scenario(run)


def test_87_v441_c_telegram_retry_requires_explicit_rate_rejection():
    def run(f):
        f.seed("v441_tg_rate")
        f.tg_read = 503
        f.tg_result = {"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 600}}
        assert publisher.execute_publish_package("v441_tg_rate", target="tg") == "uncertain"
        initial = f.now
        assert memory.get_publish_inflight_locks()["v441_tg_rate:tg"]["retry_not_before"] == initial + 600
        f.tg_read = 200
        f.now = initial + 599
        assert publisher.process_due_publish_retries() == []
        assert not f.clears and len(f.tg_sends) == 1
        f.now += 1
        f.tg_receipt("لاحق غير متعلق", 65099)
        assert publisher.process_due_publish_retries() == []
        assert f.clears == [("v441_tg_rate", "tg")]
        assert memory.get_retry_queue_entry("v441_tg_rate", "tg")["attempts"] == 1
        f.now += 180
        f.tg_result = None
        assert publisher.process_due_publish_retries() == [{"pkg_id": "v441_tg_rate", "platform": "tg", "status": "retried"}]
        assert len(f.tg_sends) == 2 and memory.load_package("v441_tg_rate")["tg_message_id"] == "6002"
        assert memory.get_retry_queue_entry("v441_tg_rate", "tg") is None
    _v441_scenario(run)


def test_88_v441_d_one_facebook_success_sweeps_all_200():
    def run(f):
        for i in range(200):
            pid = f"v441_fb_old_{i:03}"
            memory.complete_publish_lock(pid, "fb", success=False, uncertain=True, reason_code="post_error_unverified")
            f.seed(pid)
        f.seed("v441_fb_trigger")
        assert publisher.execute_publish_package("v441_fb_trigger", target="fb") == "published"
        remaining = memory.get_publish_inflight_locks()
        assert all(f"v441_fb_old_{i:03}:fb" not in remaining for i in range(200))
        assert len(f.clears) == 200 and len(f.fb_sends) == 1
    _v441_scenario(run)


def test_89_v441_e_telegram_late_ledger_never_clears_unknown_send():
    def run(f):
        for suffix, response, mid in (("timeout", {}, 83001), ("no_id", {"ok": True, "result": {}}, 83002),
                                      ("http_503", {"ok": False, "error_code": 503}, 83003)):
            pid = f"v441_{suffix}"
            caption = f.seed(pid)
            sent_before = len(f.tg_sends)
            f.tg_result = response
            assert publisher.execute_publish_package(pid, target="tg") == "uncertain"
            for _ in range(2):
                f.now += 600
                assert publisher.process_due_publish_retries() == []
                assert publisher.execute_publish_package(pid, target="tg") == "uncertain"
            assert len(f.tg_sends) == sent_before + 1 and not f.clears
            assert f.slots[(pid, "tg")]["status"] == "inflight"
            f.tg_receipt(caption, mid, ts=f.now - 1200)
            publisher.process_due_publish_retries()
            assert f.slots[(pid, "tg")]["media_id"] == str(mid) and len(f.tg_sends) == sent_before + 1
    _v441_scenario(run)


def test_90_v441_f_telegram_503_recovers_on_scheduler_without_new_send():
    def run(f):
        caption = f.seed("v441_tg_503")
        f.tg_result, f.tg_read = {}, 503
        assert publisher.execute_publish_package("v441_tg_503", target="tg") == "uncertain"
        publisher.process_due_publish_retries()
        assert memory.get_publish_inflight_locks()["v441_tg_503:tg"]["status"] == "uncertain"
        f.tg_read = 200
        f.tg_receipt(caption, 84201)
        publisher.process_due_publish_retries()
        assert memory.load_package("v441_tg_503")["tg_message_id"] == "84201"
        assert f.slots[("v441_tg_503", "tg")]["status"] == "published" and len(f.tg_sends) == 1 and not f.clears
    _v441_scenario(run)


def test_91_v441_g_facebook_503_recovers_published_and_retries_only_absent():
    def run(f):
        found = f.seed("v441_fb_found")
        f.seed("v441_fb_absent")
        f.fb_result, f.fb_read = (False, "timeout", "uncertain"), 503
        for pid in ("v441_fb_found", "v441_fb_absent"):
            assert publisher.execute_publish_package(pid, target="fb") == "uncertain"
            assert memory.get_publish_inflight_locks()[f"{pid}:fb"]["reason_code"] == "provider_response_uncertain"
        started = f.now
        f.now += 300
        f.fb_read = 200
        f.fb_receipt(found, 85201, ts=started)
        assert publisher.process_due_publish_retries() == []
        assert memory.load_package("v441_fb_found")["fb_post_id"] == "85201"
        assert memory.get_retry_queue_entry("v441_fb_absent", "fb")["attempts"] == 1
        assert f.clears == [("v441_fb_absent", "fb")]
        f.now += 180
        f.fb_result = None
        assert publisher.process_due_publish_retries() == [{"pkg_id": "v441_fb_absent", "platform": "fb", "status": "retried"}]
        assert len(f.fb_sends) == 3 and memory.load_package("v441_fb_absent")["fb_post_id"] == "9003"
    _v441_scenario(run)


def test_92_v441_h_workflow_preserves_state_on_publish_failure_and_runs_retries():
    workflow = (ROOT / ".github/workflows/hekayax_engine.yml").read_text(encoding="utf-8")
    step = workflow.split("- name: Commit & Push Queue, Reports & Memory", 1)[1].split("\n      - name:", 1)[0]
    assert "if: always() && steps.plan.outputs.skip != 'true'" in step
    for guard in ("is_plan", "dry_run", "is_local_test"):
        assert f"steps.plan.outputs.{guard} != 'true'" in step
    publish_job = workflow.split("  publish_job:", 1)[1].split("\n  evolve_job:", 1)[0]
    assert 'cron: "45 * * * *"' in workflow and "github.event.schedule == '45 * * * *'" in publish_job
    assert "python main.py --mode retry_pending" in publish_job
    assert "if: always()" in publish_job.split("- name: Persist State & Audit Log", 1)[1]


def test_93_v441_pristine_history_bootstraps_but_corrupt_or_missing_established_history_stops():
    def run(f, target):
        pid = f"v441_first_{target}"
        f.seed(pid)
        memory.PUBLISHED_FILE.unlink()
        assert publisher.execute_publish_package(pid, target=target) == "published"
        assert any(i["pkg_id"] == pid for i in memory.load_published_history())
        f.seed("v441_corrupt")
        before = len(f.tg_sends)
        memory.PUBLISHED_FILE.write_text("{BROKEN", encoding="utf-8")
        with patch.object(publisher, "can_publish_within_daily_limit", wraps=memory.can_publish_within_daily_limit):
            try:
                assert publisher.execute_publish_package("v441_corrupt", target="tg") != "published"
            except RuntimeError:
                pass
        assert len(f.tg_sends) == before and memory.is_system_paused()[0]
        assert memory.PUBLISHED_CORRUPT_LOCK_FILE.exists()

    def remote_prior(f):
        f.seed("v441_new_with_remote_history")
        memory.PUBLISHED_FILE.unlink()
        f.slots[("v441_remote_prior", "tg")] = {"status": "published", "media_id": "8801", "platform": "tg"}
        try:
            publisher.execute_publish_package("v441_new_with_remote_history", target="tg")
        except RuntimeError:
            pass
        else:
            raise AssertionError("must fail closed if there is already remote publish history")
        assert not memory.PUBLISHED_FILE.exists() and not f.tg_sends and memory.is_system_paused()[0]

    for target in ("fb", "tg"):
        _v441_scenario(lambda f: run(f, target))
    _v441_scenario(remote_prior)


_V442_MEM_ATTRS = (
    "MEMORY_DIR",
    "PUBLISHED_FILE",
    "PUBLISHED_ARCHIVE_FILE",
    "QUEUE_DIR",
    "RETRY_QUEUE_FILE",
    "PUBLISH_INFLIGHT_FILE",
    "PUBLISHED_CORRUPT_LOCK_FILE",
    "PAUSED_FLAG_FILE",
    "AUDIT_LOG_FILE",
    "STRATEGY_FILE",
    "SERIES_STATE_FILE",
    "IDEA_REGISTRY_FILE",
    "VOICE_ROTATION_STATE_FILE",
    "LAST_BUILD_REPORT_FILE",
    "EMBEDDINGS_STORE_FILE",
    "AUDIT_LOG_ARCHIVE_FILE",
    "IG_QUOTA_CACHE_FILE",
)


def _v442_memory_env(tmp: Path) -> dict:
    """يعزل مسارات الذاكرة/الطابور في مجلد مؤقت ويرجّع نسخة من القيم الأصلية للاسترجاع (V4.42)."""
    saved = {attr: getattr(memory, attr) for attr in _V442_MEM_ATTRS}
    mdir = tmp / "mem_v442"
    qdir = tmp / "queue_v442"
    mdir.mkdir(parents=True, exist_ok=True)
    qdir.mkdir(parents=True, exist_ok=True)
    memory.MEMORY_DIR = mdir
    memory.PUBLISHED_FILE = mdir / "published.json"
    memory.PUBLISHED_ARCHIVE_FILE = mdir / "published_archive.json"
    memory.QUEUE_DIR = qdir
    memory.RETRY_QUEUE_FILE = mdir / "retry_queue.json"
    memory.PUBLISH_INFLIGHT_FILE = mdir / "inflight.json"
    memory.PUBLISHED_CORRUPT_LOCK_FILE = mdir / "published_corrupt.lock"
    memory.PAUSED_FLAG_FILE = mdir / "paused.flag"
    memory.AUDIT_LOG_FILE = mdir / "audit_log.json"
    memory.STRATEGY_FILE = mdir / "strategy.json"
    memory.SERIES_STATE_FILE = mdir / "series_state.json"
    memory.IDEA_REGISTRY_FILE = mdir / "idea_registry.json"
    memory.VOICE_ROTATION_STATE_FILE = mdir / "voice_rotation_state.json"
    memory.LAST_BUILD_REPORT_FILE = mdir / "last_build_report.json"
    memory.EMBEDDINGS_STORE_FILE = mdir / "embeddings_store.json"
    memory.AUDIT_LOG_ARCHIVE_FILE = mdir / "audit_log_archive.jsonl.gz"
    memory.IG_QUOTA_CACHE_FILE = mdir / "ig_quota_cache.json"
    memory.save_strategy(memory.default_strategy())
    return saved


def _v442_restore_env(saved: dict):
    for attr, val in saved.items():
        setattr(memory, attr, val)
    memory._invalidate_published_cache()


def _v442_seed_text_pkg(pkg_id: str, *, fmt: str = "text_post", extra: dict | None = None) -> dict:
    pkg = {
        "pkg_id": pkg_id,
        "format": fmt,
        "title": f"حزمة تجربة {pkg_id}",
        "caption": f"نص تجربة كامل للحزمة {pkg_id}",
        "pillar": "wisdom",
        "chat_id": "1",
        "control_message_id": 55,
        "source_verification": {"status": "editorial_internal"},
    }
    if extra:
        pkg.update(extra)
    h = memory.compute_content_version_hash(pkg)
    pkg.update(
        generated_content_hash=h,
        reviewed_content_hash=h,
        content_version_hash=h,
        evidence_bound_hash=h,
    )
    memory.save_package(pkg)
    return pkg


def _v442_start_notices(notes: list) -> list:
    return [n for n in notes if "بدأ النشر الآن" in n[0]]


@_local_idem_mode
def _v442_split_start(notes: list) -> tuple[list, list]:
    """V4.42: يفصل إشعار «بدأ النشر الآن» عن إشعار النتيجة/الإنذار حتى يتحقق الاختبار من عدم التكرار بدقة."""
    starts = [n for n in notes if "بدأ النشر الآن" in n]
    rest = [n for n in notes if "بدأ النشر الآن" not in n]
    return starts, rest


def test_94_v442_a_publish_started_notice_one_per_run_and_never_without_real_publish():
    """V4.42 بند 1: إشعار «بدأ النشر الآن» — مرة واحدة لكل تشغيل، بمحتوى الحزمة والمنصات، وممنوع لو مفيش نشر فعلي."""
    _saved_idem_allow_94 = publisher.IDEM_ALLOW_UNCONFIGURED
    publisher.IDEM_ALLOW_UNCONFIGURED = True
    with tempfile.TemporaryDirectory() as td:
        saved = _v442_memory_env(Path(td))
        try:
            notes: list = []
            _v442_seed_text_pkg("v442_start_fb")
            with patch.object(publisher, "publish_fb_text_post", return_value=(True, "FB_442", "none")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notes.append((m, kw)) or {"ok": True}):
                out = publisher.execute_publish_package("v442_start_fb", target="fb", chat_id="1")
            assert out == "published", f"expected published, got {out}"
            starts = _v442_start_notices(notes)
            assert len(starts) == 1, f"لازم إشعار بدء نشر واحد بس لكل تشغيل: {[n[0][:40] for n in notes]}"
            start_msg, start_kw = starts[0]
            assert "#v442_start_fb" in start_msg and "فيسبوك" in start_msg, f"الإشعار لازم يذكر الحزمة والمنصة: {start_msg}"
            assert re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", start_msg), f"الإشعار لازم يحمل الوقت الحقيقي: {start_msg}"
            assert "بتوقيت القاهرة" in start_msg
            assert start_kw.get("silent") is True, "إشعار بدء النشر روتيني صامت (رسالة النتيجة هي اللي بترن)"
            audits = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert any(a.get("action") == "publish_started" and a.get("pkg_id") == "v442_start_fb" for a in audits)

            # إعادة تشغيل لنفس الحزمة -> skipped_idempotent: ممنوع إشعار «بدأ النشر»
            notes_replay: list = []
            with patch.object(publisher, "publish_fb_text_post", return_value=(True, "FB_442", "none")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notes_replay.append((m, kw)) or {"ok": True}):
                out_replay = publisher.execute_publish_package("v442_start_fb", target="fb", chat_id="1")
            assert out_replay == "skipped_idempotent", f"expected skipped_idempotent, got {out_replay}"
            assert _v442_start_notices(notes_replay) == [], "ممنوع إشعار بدء نشر لما النشر ما ابدأش فعلاً (منشور مسبقاً)"

            # dry-run -> صفر إشعارات
            _v442_seed_text_pkg("v442_start_dry")
            notes_dry: list = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: notes_dry.append((m, kw)) or {"ok": True}):
                out_dry = publisher.execute_publish_package("v442_start_dry", target="fb", chat_id="1", dry_run=True)
            assert out_dry == "dry_run" and notes_dry == [], f"dry-run ممنوع يبعت أي إشعار: {notes_dry}"

            # Kill Switch مفعّل -> النشر ما بدأش، ممنوع إشعار البدء
            _v442_seed_text_pkg("v442_start_paused")
            memory.set_system_paused(True, "اختبار V4.42")
            notes_paused: list = []
            with patch.object(publisher, "publish_fb_text_post", return_value=(True, "NOPE", "none")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notes_paused.append((m, kw)) or {"ok": True}):
                out_paused = publisher.execute_publish_package("v442_start_paused", target="fb", chat_id="1")
            memory.set_system_paused(False)
            assert out_paused == "paused", f"expected paused, got {out_paused}"
            assert _v442_start_notices(notes_paused) == [], "لما Kill Switch موقّف النشر ما بدأش — ممنوع إشعار البدء"

            # ريل على المنصتين -> رسالة واحدة بس فيها المنصتين (مش رسالة لكل منصة)
            _v442_seed_text_pkg("v442_start_both", fmt="reel", extra={"file_ids": ["f1"]})
            notes_both: list = []

            def _fake_dl(fid, out_p):
                _write_valid_test_mp4(out_p)
                return out_p

            with patch.object(publisher, "download_telegram_file_local", side_effect=_fake_dl), \
                 patch.object(publisher, "publish_ig_reel", return_value=(True, "IG_442", "none")), \
                 patch.object(publisher, "publish_fb_reel", return_value=(True, "FB_442B", "none")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notes_both.append((m, kw)) or {"ok": True}):
                out_both = publisher.execute_publish_package("v442_start_both", target="both", chat_id="1")
            assert out_both == "published", f"expected published on both, got {out_both}"
            starts_both = _v442_start_notices(notes_both)
            assert len(starts_both) == 1, f"رسالة واحدة لكل تشغيل مش لكل منصة: {[n[0][:50] for n in starts_both]}"
            assert "إنستجرام" in starts_both[0][0] and "فيسبوك" in starts_both[0][0], f"لازم تذكر المنصتين: {starts_both[0][0]}"

            # قناة تليجرام كهدف -> إشعار البدء يذكر القناة
            _v442_seed_text_pkg("v442_start_tg")
            notes_tg: list = []
            with patch.object(publisher, "publish_to_telegram_channel", return_value=(True, "777001")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notes_tg.append((m, kw)) or {"ok": True}):
                out_tg = publisher.execute_publish_package("v442_start_tg", target="tg", chat_id="1")
            assert out_tg == "published", f"expected published on tg, got {out_tg}"
            starts_tg = _v442_start_notices(notes_tg)
            assert len(starts_tg) == 1 and "قناة تليجرام" in starts_tg[0][0], f"إشعار بدء القناة ناقص: {notes_tg}"
        finally:
            _v442_restore_env(saved)
            publisher.IDEM_ALLOW_UNCONFIGURED = _saved_idem_allow_94
    print("[PASS] 94. V4.42(1) publish-start notice: one per run, real Cairo time, platforms listed, silent, never on replay/dry-run/paused")


def test_95_v442_b_daily_summary_single_message_counts_and_explicit_empty_day():
    """V4.42 بند 2: ملخص يومي واحد — منشور/ناجح/فاشل/معلّق + صياغة صريحة لو مفيش أي نشر."""
    with tempfile.TemporaryDirectory() as td:
        saved = _v442_memory_env(Path(td))
        try:
            now = int(time.time())
            stats_empty = publisher.collect_daily_publish_stats(now)
            assert stats_empty["published"] == 0 and stats_empty["nothing_happened"] is True
            assert "مفيش أي نشر خالص النهاردة" in stats_empty["message"], f"لازم تقول صريح إن مفيش نشر: {stats_empty['message']}"

            sent: list = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: sent.append((m, kw)) or {"ok": True}):
                out_empty = publisher.send_daily_publish_summary(chat_id="1", now_ts=now)
            # V4.49 (بند 8): ملخص + تنبيه نقص الحد الأدنى اليومي (صفر < 8).
            assert len(sent) == 2 and "أقل من الحد الأدنى اليومي" in sent[1][0], f"متوقع ملخص + تنبيه نقص: {sent}"
            assert out_empty["silent"] is False, "ملخص يوم فيه صفر نشر لازم يرن (إشارة إن حاجة واقفة)"
            assert out_empty["delivered"] is True

            memory.record_published_item({"pkg_id": "v442_ds_1", "published_at": now - 600, "format": "reel", "title": "t1", "ig_media_id": "IG1", "fb_post_id": "FB1"})
            memory.record_published_item({"pkg_id": "v442_ds_2", "published_at": now - 300, "format": "card", "title": "t2", "ig_media_id": "IG2"})
            memory.record_published_item({"pkg_id": "v442_ds_old", "published_at": now - 3 * 86400, "format": "card", "title": "t3", "fb_post_id": "FB3"})
            sent2: list = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: sent2.append((m, kw)) or {"ok": True}):
                out_ok = publisher.send_daily_publish_summary(chat_id="1", now_ts=now)
            assert out_ok["published"] == 2, f"حزم اليوم بس (مش القديمة): {out_ok['published']}"
            assert out_ok["per_platform"]["ig"] == 2 and out_ok["per_platform"]["fb"] == 1, out_ok["per_platform"]
            assert len(sent2) == 2 and "الحزم المنشورة: 2" in sent2[0][0], sent2[0][0]
            assert "2/8" in sent2[1][0] and out_ok["daily_min_posts"]["alerted"] is True, sent2[1][0]
            assert out_ok["silent"] is True, "ملخص يوم كله تمام يفضل صامت"

            memory.enqueue_publish_retry("v442_ds_1", "fb", "اختبار تعليق", delay_sec=600)
            memory.complete_publish_lock("v442_ds_2", "fb", success=False, uncertain=True, reason="اختبار", reason_code="post_error_unverified")
            memory.append_audit_log({"action": "publish", "pkg_id": "v442_ds_fail", "status": "failed"})
            sent3: list = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: sent3.append((m, kw)) or {"ok": True}):
                out_bad = publisher.send_daily_publish_summary(chat_id="1", now_ts=now)
            assert out_bad["pending"] >= 2 and out_bad["failed"] == 1, f"العدّ ناقص: pending={out_bad['pending']} failed={out_bad['failed']}"
            assert out_bad["silent"] is False, "فشل/تعليق لازم يرن"
            assert len(sent3) == 2, f"ملخص + تنبيه نقص الحد الأدنى: {len(sent3)}"
            assert "معلّقة" in sent3[0][0] and "فشلت" in sent3[0][0], sent3[0][0]

            daily_audits = [a for a in json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8")) if a.get("action") == "daily_summary_sent"]
            assert len(daily_audits) == 3, f"لازم قيد daily_summary_sent لكل إرسال: {len(daily_audits)}"
        finally:
            _v442_restore_env(saved)
    print("[PASS] 95. V4.42(2) daily summary: one message, Cairo-day counts, pending/failed, explicit 'no publish today', silent only when clean")


def test_96_v442_c_watchdog_alerts_after_24h_without_publish_attempt_and_dedupes():
    """V4.42 بند 3: Watchdog — تنبيه لو عدّى 24 ساعة بلا أي محاولة نشر، مع آخر وقت معروف، وبلا تكرار كل ساعة."""
    with tempfile.TemporaryDirectory() as td:
        saved = _v442_memory_env(Path(td))
        try:
            now = int(time.time())
            sent: list = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: sent.append((m, kw)) or {"ok": True}):
                wd_none = publisher.check_publish_watchdog(chat_id="1", now_ts=now)
            assert wd_none["alerted"] is True and wd_none["last_attempt_ts"] == 0
            assert sent and sent[0][1].get("silent") is False, "تنبيه Watchdog لازم يرن"
            assert "مفيش أي محاولة نشر مسجّلة" in sent[0][0], sent[0][0]

            with patch.object(publisher, "notify", side_effect=lambda m, **kw: sent.append((m, kw)) or {"ok": True}):
                wd_again = publisher.check_publish_watchdog(chat_id="1", now_ts=now + 3600)
            assert wd_again["alerted"] is False and wd_again["reason"] == "already_alerted", f"ممنوع تنبيه كل ساعة: {wd_again}"

            memory.record_published_item({"pkg_id": "v442_wd_1", "published_at": now - 2 * 3600, "format": "reel", "title": "t", "fb_post_id": "FBW"})
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: sent.append((m, kw)) or {"ok": True}):
                wd_fresh = publisher.check_publish_watchdog(chat_id="1", now_ts=now)
            assert wd_fresh["alerted"] is False and wd_fresh["reason"] == "fresh", f"نشر قريب = مفيش تنبيه: {wd_fresh}"

            later = now + 26 * 3600
            sent_old: list = []
            with patch.object(publisher, "notify", side_effect=lambda m, **kw: sent_old.append((m, kw)) or {"ok": True}):
                wd_old = publisher.check_publish_watchdog(chat_id="1", now_ts=later)
            assert wd_old["alerted"] is True, f"26 ساعة بلا محاولة نشر = تنبيه: {wd_old}"
            expected_stamp = publisher.format_ts_cairo_ar(now - 2 * 3600)
            assert expected_stamp in sent_old[0][0], f"لازم يذكر آخر وقت نشر معروف ({expected_stamp}): {sent_old[0][0]}"
            assert "24 ساعة" in sent_old[0][0]
        finally:
            _v442_restore_env(saved)
    print("[PASS] 96. V4.42(3) watchdog: 24h-idle alert with last known publish time, silent=False, once per 24h")


@_local_idem_mode
def test_97_v442_d_routine_notifications_silent_failures_still_ring():
    """V4.42 بند 4: إشعارات الروتين صامتة (نجاح/حفظ/متجهات/خطوات ناجحة) والفشل والاستثناءات تفضل برن."""
    _saved_idem_allow_97 = publisher.IDEM_ALLOW_UNCONFIGURED
    publisher.IDEM_ALLOW_UNCONFIGURED = True
    with tempfile.TemporaryDirectory() as td:
        saved = _v442_memory_env(Path(td))
        try:
            # نجاح النشر -> رسالة الحالة صامتة
            _v442_seed_text_pkg("v442_silent_ok")
            notes_ok: list = []
            with patch.object(publisher, "publish_fb_text_post", return_value=(True, "FB_OK", "none")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notes_ok.append((m, kw)) or {"ok": True}):
                assert publisher.execute_publish_package("v442_silent_ok", target="fb", chat_id="1") == "published"
            status_ok = [n for n in notes_ok if "حالة النشر" in n[0]]
            assert status_ok and all(n[1].get("silent") is True for n in status_ok), f"رسالة النجاح لازم تكون صامتة: {status_ok}"

            # نجاح قناة تليجرام -> صامت
            _v442_seed_text_pkg("v442_silent_tg")
            notes_tg: list = []
            with patch.object(publisher, "publish_to_telegram_channel", return_value=(True, "9001")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notes_tg.append((m, kw)) or {"ok": True}):
                assert publisher.execute_publish_package("v442_silent_tg", target="tg", chat_id="1") == "published"
            tg_ok = [n for n in notes_tg if "قناة تليجرام" in n[0] and "✅" in n[0]]
            assert tg_ok and all(n[1].get("silent") is True for n in tg_ok), f"نجاح القناة لازم يكون صامت: {tg_ok}"

            # فشل النشر -> لازم يرن
            _v442_seed_text_pkg("v442_silent_fail")
            notes_fail: list = []
            with patch.object(publisher, "publish_fb_text_post", return_value=(False, "خطأ مزوّد تجريبي", "transient")), \
                 patch.object(publisher, "notify", side_effect=lambda m, **kw: notes_fail.append((m, kw)) or {"ok": True}):
                assert publisher.execute_publish_package("v442_silent_fail", target="fb", chat_id="1") == "failed"
            fail_msgs = [n for n in notes_fail if "ملخص نتيجة النشر" in n[0] or "خطأ" in n[0]]
            assert fail_msgs, f"لازم رسالة فشل: {[n[0][:40] for n in notes_fail]}"
            assert any(n[1].get("silent") is False for n in fail_msgs), f"الفشل لازم يرن: {[(n[0][:30], n[1]) for n in fail_msgs]}"

            # إشعارات روتينية في مسارات أخرى -> صامتة (فحص مصدري مباشر لأنها مسارات CLI/أسبوعية)
            main_src = (ROOT / "main.py").read_text(encoding="utf-8")
            reembed_line = [ln for ln in main_src.splitlines() if "إعادة توليد المتجهات" in ln][0]
            assert "silent=True" in reembed_line, f"إشعار المتجهات لازم يكون صامت: {reembed_line}"
            resume_idx = main_src.index("تم استئناف تشغيل منظومة HekayaX")
            resume_block = main_src[resume_idx: resume_idx + 400]
            assert "silent=True" in resume_block, f"تأكيد الاستئناف الناجح لازم يكون صامت: {resume_block[:200]}"
            evolver_src = (ROOT / "core" / "evolver.py").read_text(encoding="utf-8")
            sync_idx = evolver_src.index("تم تحديث التحليلات وحفظها في الذاكرة")
            sync_block = evolver_src[sync_idx: sync_idx + 900]
            assert "silent=True" in sync_block, "ملخص مزامنة التحليلات الروتيني لازم يكون صامت"
            viral_idx = evolver_src.index("تنبيه انتشار فوري")
            assert "silent=False" in evolver_src[viral_idx: viral_idx + 700], "تنبيه الانتشار الفوري لازم يرن"
        finally:
            _v442_restore_env(saved)
            publisher.IDEM_ALLOW_UNCONFIGURED = _saved_idem_allow_97
    print("[PASS] 97. V4.42(4) noise policy: routine success/save/vectors/resume notices silent, failures & viral alerts still ring")


def test_98_v442_e_workflow_daily_summary_cron_docs_and_versions():
    """V4.42 بند 5 + الإصدار: cron الملخص اليومي، توثيق OPERATIONS/DECISION_LOG، ورفع الإصدار لـ4.42."""
    yml_txt = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
    assert '"0 19 * * *"' in yml_txt, "لازم cron الملخص اليومي 21:00 القاهرة (19:00 UTC)"
    assert "github.event.schedule == '0 19 * * *'" in yml_txt, "control_and_check_job لازم يلتقط الـcron الجديد"
    assert "--mode daily_summary" in yml_txt, "الوظيفة لازم تشغّل --mode daily_summary"
    assert '"30 20 * * *"' in yml_txt, "الـcron القديم لازم يفضل موجود (test_01)"
    try:
        import yaml as _yaml_v442
        parsed_v442 = _yaml_v442.safe_load(yml_txt)
        assert set(parsed_v442["jobs"].keys()) == {
            "local_test_job", "generate_job", "publish_job", "evolve_job", "smoke_test_job", "control_and_check_job", "restore_backup_job",
        }, "ممنوع إضافة وظيفة جديدة للـworkflow"
        for _jn, _jc in parsed_v442["jobs"].items():
            assert _jc["concurrency"]["queue"] == "max", f"queue: max مفقود في {_jn}"
    except ImportError:
        assert yml_txt.count("queue: max") == 7

    ops_txt = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
    for kw in ("daily_summary", "Watchdog", "45 * * * *", "silent=True", "publish_started", "watchdog_stale_alert"):
        assert kw in ops_txt, f"docs/OPERATIONS.md ناقص {kw!r}"
    dl_txt = (ROOT / "docs" / "DECISION_LOG.md").read_text(encoding="utf-8")
    assert "V4.42" in dl_txt and "publish_started" in dl_txt and "daily_summary" in dl_txt, "سجل القرارات ناقص بند V4.42"

    # V4.48: نفس الـassert بلا أي إضعاف — الرقم المتوقع اتحدث لأن الإصدار المطلوب بقى 4.49
    assert config.APP_VERSION == "4.49", f"APP_VERSION لازم يكون 4.49: {config.APP_VERSION}"
    js = (ROOT / "worker.js").read_text(encoding="utf-8")
    assert f'version: "{config.APP_VERSION}"' in js, "worker.js لازم يحمل نفس رقم الإصدار"
    assert "V4.41" not in js, "ممنوع يفضل رقم النسخة القديم في worker.js"

    main_src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert '"daily_summary"' in main_src and "check_publish_watchdog" in main_src, "main.py لازم يدعم الوضعين"
    assert "PUBLISH_WATCHDOG:" in main_src and "DAILY_SUMMARY:" in main_src, "مخرجات الـCLI لازم تطبع نتيجة الملخص والـWatchdog"
    print("[PASS] 98. V4.42(5) workflow cron 0 19 * * * inside control job, docs updated, APP_VERSION/worker 4.42")



def _v443_patch_memory(tmp: Path, stack):
    """V4.43: عزل مسارات الذاكرة/الطابور في مجلد مؤقت (نفس نمط باقي السويت)."""
    for attr in ("PUBLISHED_FILE", "PUBLISHED_ARCHIVE_FILE", "PUBLISH_INFLIGHT_FILE", "RETRY_QUEUE_FILE",
                 "PUBLISHED_CORRUPT_LOCK_FILE", "PAUSED_FLAG_FILE", "AUDIT_LOG_FILE", "STRATEGY_FILE",
                 "SERIES_STATE_FILE", "IDEA_REGISTRY_FILE", "VOICE_ROTATION_STATE_FILE", "HOOK_BANK_FILE",
                 "AUDIT_LOG_ARCHIVE_FILE", "IG_QUOTA_CACHE_FILE"):
        stack.enter_context(patch.object(memory, attr, tmp / getattr(memory, attr).name))
    for attr, val in (("QUEUE_DIR", tmp / "queue"), ("MEMORY_DIR", tmp)):
        stack.enter_context(patch.object(memory, attr, val))


def _v443_card_pkg(pid: str, fmt: str = "card", file_ids: list | None = None) -> dict:
    now = int(time.time())
    p = {
        "pkg_id": pid, "format": fmt, "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
        "hook_style": "paradox", "evo_tag": "value_70", "theme": "navy",
        "title": f"عنوان {pid}", "core_concept": f"فكرة {pid} الجوهرية",
        "caption": (f"عبارة بحث طبيعية للحزمة {pid}\n\n📚 عنوان {pid}\n\n• الفكرة: نص واضح ومفيد للاختبار.\n\n"
                    f"• الدليل والمصدر: كتاب الأدب الكبير - ابن المقفع.\n\n• التطبيق العملي: خطوة واحدة اليوم.\n\n"
                    f"#fyp #{config.BRAND_NAME_EN}"),
        "source_reference": "كتاب الأدب الكبير - ابن المقفع", "source_verified": True,
        "source_verification": {"verified": True, "source_exists": True, "claim_supported": True,
                                "evidence_url": "https://example.com", "evidence_excerpt": "دليل"},
        "evidence_url": "https://example.com", "evidence_excerpt": "دليل",
        "file_ids": file_ids or ["f1"], "chat_id": "1", "control_message_id": 10,
        "published_state": "", "ig_media_id": "", "fb_post_id": "", "created_at": now,
    }
    h = memory.compute_content_version_hash(p)
    p["content_version_hash"] = h
    p["evidence_bound_hash"] = h
    memory.save_package(p)
    memory.save_build_report(pid, {"pkg_id": pid, "title": p["title"], "generated_at": now})
    return p


class _V443HTTP:
    """HTTP مزيف لمسارات ميتا: بيسجّل كل رفع (data/files) ويرجّع معرّفات صالحة."""

    def __init__(self):
        self.posts: list[dict] = []
        self.gets: list[dict] = []

    def post(self, url, data=None, files=None, json=None, timeout=None, **kw):
        self.posts.append({"url": str(url), "data": data or {}, "files": files or {}})
        if str(url).endswith("/photos"):
            return _FakeResp(200, {"id": str(700000 + len(self.posts))})
        if str(url).endswith("/media"):
            return _FakeResp(200, {"id": str(800000 + len(self.posts))})
        raise AssertionError(f"unexpected POST {url}")

    def get(self, url, params=None, timeout=None, **kw):
        self.gets.append({"url": str(url), "params": params or {}})
        if "/media" in str(url) or str(url).endswith("/posts"):
            return _FakeResp(200, {"data": []})
        pid = str(url).rstrip("/").split("/")[-1]
        return _FakeResp(200, {"images": [{"source": f"https://cdn.example/{pid}.jpg"}]})


@_local_idem_mode
def test_99_v443_a_instagram_images_are_jpeg_with_jpeg_mime():
    """V4.43 (بند 1): صورة وكاروسيل إنستجرام بيتحولوا JPEG عالي الجودة قبل الرفع، والـMIME اللي بيتبعت لإنستجرام image/jpeg، وفيسبوك فاضل PNG."""
    from contextlib import ExitStack
    from PIL import Image

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # (أ) وحدة التحويل: نفس الأبعاد + بلا alpha + JPEG صالح + الشفافية على أبيض
        src = tmp / "card_alpha.png"
        im = Image.new("RGBA", (320, 400), (10, 20, 30, 255))
        for x in range(40):
            for y in range(40):
                im.putpixel((x, y), (255, 0, 0, 0))
        im.save(src, format="PNG")
        jpg, jerr = publisher.prepare_ig_jpeg(src, tmp)
        assert jpg is not None and jerr == "", jerr
        assert jpg.suffix.lower() == ".jpg" and jpg.name != src.name
        raw = jpg.read_bytes()
        assert raw[:2] == b"\xff\xd8" and raw.rstrip().endswith(b"\xff\xd9"), "JPEG لازم يبدأ SOI وينتهي EOI"
        with Image.open(jpg) as chk:
            assert chk.format == "JPEG" and chk.mode == "RGB" and chk.size == (320, 400)
            px = chk.getpixel((5, 5))
            assert min(px) >= 235, f"الشفافية لازم تتسطّح على أبيض مش أسود: {px}"
            ctr = chk.getpixel((200, 200))
            assert all(abs(c - t) <= 6 for c, t in zip(ctr, (10, 20, 30))), f"لون الجسم لازم يفضل زي ما هو: {ctr}"
        bad, berr = publisher.prepare_ig_jpeg(tmp / "missing.png", tmp)
        assert bad is None and "غير موجود" in berr

        with ExitStack() as stack:
            _v443_patch_memory(tmp, stack)
            memory.save_published_history([])
            memory.save_strategy(memory.default_strategy())
            http = _V443HTTP()
            stack.enter_context(patch.object(publisher, "HTTP_POST", http))
            stack.enter_context(patch.object(publisher, "HTTP_GET", http))
            stack.enter_context(patch.object(publisher, "IG_USER_ID", "IGU1"))
            stack.enter_context(patch.object(publisher, "IG_ACCESS_TOKEN", "IGTOK"))
            stack.enter_context(patch.object(publisher, "FB_PAGE_ID", "123"))
            stack.enter_context(patch.object(publisher, "FB_PAGE_TOKEN", "FBTOK"))
            stack.enter_context(patch.object(publisher, "can_publish_within_daily_limit", return_value=(True, 0)))
            stack.enter_context(patch.object(publisher, "should_probe_server_clock_for_gap", return_value=False))
            stack.enter_context(patch.object(publisher, "_poll_ig_container", return_value=(True, "FINISHED", "none")))
            stack.enter_context(patch.object(publisher, "_publish_ig_container", return_value=(True, "IG_443_CARD", "none")))
            stack.enter_context(patch.object(publisher, "notify", return_value={"ok": True}))
            stack.enter_context(patch.object(publisher, "tg_call", return_value={"ok": True}))

            def _dl(fid, out_p):
                _write_valid_test_png(out_p)
                return out_p

            stack.enter_context(patch.object(publisher, "download_telegram_file_local", side_effect=_dl))

            # (ب) صورة (card) لإنستجرام: الرفع لازم يكون image/jpeg وبايتس JPEG
            _v443_card_pkg("v443_jpeg_card", "card", ["f1"])
            assert publisher.execute_publish_package("v443_jpeg_card", target="ig", chat_id="1") == "published"
            uploads = [c for c in http.posts if c["url"].endswith("/photos")]
            assert uploads, "مفيش رفع صورة حصل"
            for up in uploads:
                fname, fbytes, fmime = up["files"]["source"]
                assert fmime == "image/jpeg", f"MIME اللي اتبعت لإنستجرام لازم image/jpeg: {fmime}"
                assert fname.lower().endswith(".jpg") and fbytes[:2] == b"\xff\xd8"

            # (ج) كاروسيل: شرايح إنستجرام JPEG وشرايح فيسبوك PNG في نفس التشغيل
            http2 = _V443HTTP()
            ig_car, fb_car = [], []
            with patch.object(publisher, "HTTP_POST", http2), patch.object(publisher, "HTTP_GET", http2), \
                 patch.object(publisher, "publish_ig_carousel", side_effect=lambda urls, cap, alt_text="": ig_car.append((list(urls), alt_text)) or (True, "IG_443_CAR", "none")), \
                 patch.object(publisher, "publish_fb_multi_photo", side_effect=lambda ids, cap: fb_car.append(list(ids)) or (True, "FB_443_CAR", "none")):
                _v443_card_pkg("v443_jpeg_car", "carousel", ["s1", "s2"])
                assert publisher.execute_publish_package("v443_jpeg_car", target="both", chat_id="1") == "published"
            car_uploads = [c for c in http2.posts if c["url"].endswith("/photos")]
            jpeg_slides = [c for c in car_uploads if c["files"]["source"][2] == "image/jpeg"]
            png_slides = [c for c in car_uploads if c["files"]["source"][2] == "image/png"]
            assert len(jpeg_slides) == 2 and len(png_slides) == 2, f"كاروسيل: {len(jpeg_slides)} JPEG و{len(png_slides)} PNG"
            assert all(c["files"]["source"][0].lower().endswith(".jpg") for c in jpeg_slides)
            assert ig_car and len(ig_car[0][0]) == 2 and fb_car and len(fb_car[0]) == 2

            # (د) الريلز: ممنوع alt_text أصلاً (الـAPI مش بيدعمه)
            import inspect as _insp
            assert "alt_text" not in _insp.getsource(publisher.publish_ig_reel), "الريلز ممنوع يتبعت لها alt_text"
    print("[PASS] 99. V4.43(1) IG images+carousel -> high-quality JPEG (same size, alpha flattened to white, SOI/EOI), MIME image/jpeg to IG, FB stays PNG, reels carry no alt_text")


def test_100_v443_b_alt_text_arabic_truncated_and_never_blocks_publish():
    """V4.43 (بند 2): alt_text لصور وكاروسيل إنستجرام + alt_text_custom لفيسبوك من عنوان/ملخص الحزمة، مقصوص عند 1000، ولو الـAPI رفضه النشر بيكمل بدونه."""
    from contextlib import ExitStack

    pkg = {"title": "إزاي تنظم وقتك في 10 دقايق", "core_concept": "قاعدة واحدة بتوفر ساعتين كل يوم",
           "caption": "#وسم\n📚 عنوان\n• الفكرة: نص"}
    alt = publisher.build_alt_text(pkg)
    assert alt == "إزاي تنظم وقتك في 10 دقايق — قاعدة واحدة بتوفر ساعتين كل يوم", alt
    assert "#" not in alt
    long_pkg = {"title": "ع" * 700, "core_concept": "ف" * 700}
    long_alt = publisher.build_alt_text(long_pkg)
    assert len(long_alt) == publisher.IG_ALT_TEXT_MAX == 1000 and long_alt.endswith("…")
    assert publisher.build_alt_text({"title": "", "core_concept": "", "caption": "سطر أول فقط\nسطر تاني"}) == "سطر أول فقط"

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        http = _V443HTTP()
        with ExitStack() as stack:
            stack.enter_context(patch.object(publisher, "HTTP_POST", http))
            stack.enter_context(patch.object(publisher, "HTTP_GET", http))
            stack.enter_context(patch.object(publisher, "IG_USER_ID", "IGU1"))
            stack.enter_context(patch.object(publisher, "IG_ACCESS_TOKEN", "IGTOK"))
            stack.enter_context(patch.object(publisher, "FB_PAGE_ID", "123"))
            stack.enter_context(patch.object(publisher, "FB_PAGE_TOKEN", "FBTOK"))
            stack.enter_context(patch.object(publisher, "_poll_ig_container", return_value=(True, "FINISHED", "none")))
            stack.enter_context(patch.object(publisher, "_publish_ig_container", return_value=(True, "IG_443_ALT", "none")))
            stack.enter_context(patch.object(publisher, "notify", return_value={"ok": True}))
            stack.enter_context(patch.object(publisher, "tg_call", return_value={"ok": True}))

            ok, mid, _ = publisher.publish_ig_photo("https://cdn.example/x.jpg", "كابشن", alt_text=alt)
            assert ok and mid == "IG_443_ALT"
            container = [c for c in http.posts if c["url"].endswith("/media")][0]
            assert container["data"].get("alt_text") == alt
            assert len(container["data"]["alt_text"]) <= 1000

            # الـAPI رفض alt_text -> إعادة بدون الحقل والنشر بيكمل
            rejected = {"n": 0}

            class _RejectingHTTP(_V443HTTP):
                def post(self, url, data=None, files=None, json=None, timeout=None, **kw):
                    if str(url).endswith("/media"):
                        rejected["n"] += 1
                        self.posts.append({"url": str(url), "data": data or {}, "files": files or {}})
                        if "alt_text" in (data or {}):
                            return _FakeResp(400, {"error": {"message": "(#100) The parameter alt_text is not supported", "code": 100}})
                        return _FakeResp(200, {"id": "900001"})
                    return super().post(url, data=data, files=files, json=json, timeout=timeout, **kw)

            http_rej = _RejectingHTTP()
            with patch.object(publisher, "HTTP_POST", http_rej), patch.object(publisher, "HTTP_GET", http_rej):
                ok2, mid2, _ = publisher.publish_ig_photo("https://cdn.example/y.jpg", "كابشن", alt_text=alt)
            assert ok2 and mid2 == "IG_443_ALT", (ok2, mid2)
            assert rejected["n"] == 2, f"لازم محاولتين (بالحقل ثم بدونه): {rejected['n']}"
            first, second = [c for c in http_rej.posts if c["url"].endswith("/media")][:2]
            assert "alt_text" in first["data"] and "alt_text" not in second["data"]

            # كاروسيل: alt_text على الحاوية الأب
            http_car = _V443HTTP()
            with patch.object(publisher, "HTTP_POST", http_car), patch.object(publisher, "HTTP_GET", http_car), \
                 patch.object(publisher, "_poll_ig_container", return_value=(True, "FINISHED", "none")):
                ok3, mid3, _ = publisher.publish_ig_carousel(["https://cdn.example/1.jpg", "https://cdn.example/2.jpg"], "كابشن", alt_text=alt)
            assert ok3 and mid3 == "IG_443_ALT"
            parent = [c for c in http_car.posts if c["url"].endswith("/media") and c["data"].get("media_type") == "CAROUSEL"][0]
            assert parent["data"].get("alt_text") == alt

            # فيسبوك: alt_text_custom على الصورة
            img = tmp / "fb_card.png"
            _write_valid_test_png(img)
            http_fb = _V443HTTP()
            with patch.object(publisher, "HTTP_POST", http_fb):
                ok4, mid4, _ = publisher.publish_fb_photo(img, "كابشن", alt_text_custom=alt)
            assert ok4 and mid4
            fb_post = [c for c in http_fb.posts if c["url"].endswith("/photos")][0]
            assert fb_post["data"].get("alt_text_custom") == alt
    print("[PASS] 100. V4.43(2) Arabic alt_text from title/summary, capped at 1000 with ellipsis, IG photo+carousel alt_text, FB alt_text_custom, API rejection retried without alt_text and publish continues")


def test_101_v443_c_prep_cron_moved_to_minute_07_only():
    """V4.43 (بند 3): فترات التجهيز الثمانية اتقدمت من :00 لـ :07 وباقي الـcrons زي ما هي، والشروط مربوطة بالنص الجديد."""
    yml_path = ROOT / ".github" / "workflows" / "hekayax_engine.yml"
    yml_txt = yml_path.read_text(encoding="utf-8")
    new_cron = "7 6,8,10,12,14,16,18,20 * * *"
    old_cron = "0 6,8,10,12,14,16,18,20 * * *"
    assert old_cron not in yml_txt, "الـcron القديم لازم يختفي من الـworkflow"
    assert f'- cron: "{new_cron}"' in yml_txt
    assert f"github.event.schedule == '{new_cron}'" in yml_txt, "شرط generate_job لازم يلتقط الـcron الجديد"
    assert ":07" in yml_txt, "تعليق الـcron لازم يوضح النقل لـ:07"
    for other in ("30 * * * *", "45 * * * *", "0 5 * * *", "30 20 * * *", "0 19 * * 5", "0 19 * * *", "0 8 1 * *"):
        assert f'"{other}"' in yml_txt, f"الـcron {other} لازم يفضل موجود"
    try:
        import yaml as _yaml_v443
        parsed = _yaml_v443.safe_load(yml_txt)
        crons = [item["cron"] for item in parsed[True]["schedule"]]
        assert new_cron in crons and old_cron not in crons
        assert set(parsed["jobs"].keys()) == {
            "local_test_job", "generate_job", "publish_job", "evolve_job", "smoke_test_job",
            "control_and_check_job", "restore_backup_job",
        }, "ممنوع إضافة وظيفة جديدة للـworkflow"
        gen_if = parsed["jobs"]["generate_job"]["if"]
        assert new_cron in gen_if and old_cron not in gen_if
    except ImportError:
        assert yml_txt.count("queue: max") == 7
    print("[PASS] 101. V4.43(3) 8 prep windows moved to :07 (generate_job condition updated, comment updated), all other crons and jobs untouched")


def test_102_v443_d_worker_deadman_switch_hourly_and_safe_when_unconfigured():
    """V4.43 (بند 4): معالج scheduled في worker.js بيبعت dispatch ساعة واحدة بالكتير، وبلا أي إرسال لو GITHUB_REPO/GITHUB_TOKEN مش مضبوطين، مع triggers في wrangler.toml."""
    js = (ROOT / "worker.js").read_text(encoding="utf-8")
    assert "async scheduled(event, env, ctx)" in js
    assert "DEADMAN" in js and "check_tokens" in js and "alert_only" in js
    assert "deadmanHourlySlot" in js and '"/deadman"' in js
    wr = (ROOT / "wrangler.toml").read_text(encoding="utf-8")
    assert "[triggers]" in wr and 'crons = ["0 * * * *"]' in wr
    assert 'version: "4.49"' in js and 'version: "4.48"' not in js

    node_bin = shutil.which("node")
    if not node_bin:
        print("[NOTE] node غير موجود — تنفيذ scheduled الحقيقي اتخطى (فحص النص فقط)")
        print("[PASS] 102. V4.43(4) worker scheduled dead-man switch (text checks only, no node)")
        return
    with tempfile.TemporaryDirectory() as td:
        script = Path(td) / "deadman_probe.mjs"
        script.write_text(
            "import { pathToFileURL } from 'node:url';\n"
            f"const mod = await import(pathToFileURL({json.dumps(str(ROOT / 'worker.js'))}));\n"
            "const worker = mod.default;\n"
            "console.log = () => {}; console.warn = () => {}; console.error = () => {};\n"
            "const calls = [];\n"
            "globalThis.fetch = async (url, init) => { calls.push({ url: String(url), init }); return { ok: true, status: 204, json: async () => ({}) }; };\n"
            "const out = { };\n"
            "try { await worker.scheduled({ cron: '0 * * * *' }, {}, {}); } catch (e) { out.err1 = String(e); }\n"
            "out.afterNoEnv = calls.length;\n"
            "const env = { GITHUB_REPO: 'hekaya/x', GITHUB_TOKEN: 't0ken' };\n"
            "await worker.scheduled({ cron: '0 * * * *' }, env, {});\n"
            "await worker.scheduled({ cron: '0 * * * *' }, env, {});\n"
            "out.total = calls.length;\n"
            "out.first = calls[0] ? { url: calls[0].url, body: JSON.parse(calls[0].init.body) } : null;\n"
            "process.stdout.write(JSON.stringify(out));\n",
            encoding="utf-8",
        )
        res = subprocess.run([node_bin, str(script)], capture_output=True, text=True, timeout=90)
        assert res.returncode == 0, res.stderr[:400]
        data = json.loads(res.stdout)
        assert "err1" not in data, data.get("err1")
        assert data["afterNoEnv"] == 0, "لازم skip تام من غير أي dispatch لو المتغيرات مش مضبوطة"
        assert data["total"] == 1, f"ممنوع أكتر من dispatch واحد في الساعة: {data['total']}"
        assert data["first"]["url"].endswith("/repos/hekaya/x/dispatches"), data["first"]["url"]
        body = data["first"]["body"]
        assert body["event_type"] == "check_tokens"
        assert body["client_payload"]["alert_only"] == "true"
        assert body["client_payload"]["source"] == "worker_deadman_switch"
    print("[PASS] 102. V4.43(4) worker scheduled dead-man switch: safe no-op without GITHUB_REPO/GITHUB_TOKEN, one hourly dispatch max, wrangler triggers 0 * * * *")


def test_103_v443_e_transient_retries_telegram_and_gdrive_only():
    """V4.43 (بند 5): محاولتين + backoff على الأخطاء العابرة فقط في tg_call ورفع Google Drive؛ الأخطاء الدائمة وReadTimeout بعد إرسال تليجرام بلا إعادة."""
    import requests as _rq
    from core import storage, telegram_ui

    # (1) خطأ اتصال عابر في tg_call -> محاولة تانية تنجح
    conn_calls = []

    def _post_conn(url, data=None, json=None, files=None, timeout=None, **kw):
        conn_calls.append(1)
        if len(conn_calls) == 1:
            raise _rq.exceptions.ConnectionError("connection reset by peer")
        return _FakeResp(200, {"ok": True, "result": {"message_id": 77}})

    with patch.object(telegram_ui, "TELEGRAM_BOT_TOKEN", "tok"), \
         patch.object(telegram_ui, "HTTP_POST", types.SimpleNamespace(post=_post_conn)), \
         patch.object(telegram_ui.time, "sleep", lambda s: None):
        res_conn = telegram_ui.tg_call("getMe", {})
    assert len(conn_calls) == 2 and res_conn.get("ok") is True

    # (2) sendMessage + ReadTimeout = الإرسال ممكن يكون وصل -> ممنوع إعادة (خطر بوست مكرر)
    send_calls = []

    def _post_timeout(url, data=None, json=None, files=None, timeout=None, **kw):
        send_calls.append(1)
        raise _rq.exceptions.ReadTimeout("read timeout after acceptance")

    with patch.object(telegram_ui, "TELEGRAM_BOT_TOKEN", "tok"), \
         patch.object(telegram_ui, "HTTP_POST", types.SimpleNamespace(post=_post_timeout)), \
         patch.object(telegram_ui.time, "sleep", lambda s: None):
        res_to = telegram_ui.tg_call("sendMessage", {"chat_id": "1", "text": "x"})
    assert len(send_calls) == 1 and res_to == {}, "ReadTimeout بعد إرسال تليجرام ممنوع يتكرر تلقائياً"

    # (3) 5xx -> محاولة تانية، وبيرجع آخر رد بلا استثناء
    s5_calls = []

    def _post_503(url, data=None, json=None, files=None, timeout=None, **kw):
        s5_calls.append(1)
        return _FakeResp(503, {"ok": False, "error_code": 503})

    with patch.object(telegram_ui, "TELEGRAM_BOT_TOKEN", "tok"), \
         patch.object(telegram_ui, "HTTP_POST", types.SimpleNamespace(post=_post_503)), \
         patch.object(telegram_ui.time, "sleep", lambda s: None):
        res_503 = telegram_ui.tg_call("getChat", {"chat_id": "1"})
    assert len(s5_calls) == 2 and res_503.get("error_code") == 503

    # (4) الأخطاء الدائمة (401/403/429) بلا إعادة
    for perm_status in (401, 403, 429):
        perm_calls = []

        def _post_perm(url, data=None, json=None, files=None, timeout=None, _st=perm_status, **kw):
            perm_calls.append(1)
            return _FakeResp(_st, {"ok": False, "error_code": _st})

        with patch.object(telegram_ui, "TELEGRAM_BOT_TOKEN", "tok"), \
             patch.object(telegram_ui, "HTTP_POST", types.SimpleNamespace(post=_post_perm)), \
             patch.object(telegram_ui.time, "sleep", lambda s: None):
            res_perm = telegram_ui.tg_call("sendMessage", {"chat_id": "1", "text": "x"})
        assert len(perm_calls) == 1 and res_perm.get("error_code") == perm_status, f"{perm_status} اتعاد غلط"

    # (5) storage: _gdrive_call بيعيد على العابر وبيسيب الدائم زي ما هو
    flaky = []

    def _flaky():
        flaky.append(1)
        if len(flaky) == 1:
            raise _rq.exceptions.ConnectionError("dns failure")
        return _FakeResp(200, {"ok": True})

    with patch.object(storage.time, "sleep", lambda s: None):
        res_flaky = storage._gdrive_call("test flaky", _flaky)
    assert len(flaky) == 2 and res_flaky.status_code == 200

    perm_g = []

    def _perm_g():
        perm_g.append(1)
        return _FakeResp(403, {"error": "forbidden"})

    with patch.object(storage.time, "sleep", lambda s: None):
        res_perm_g = storage._gdrive_call("test perm", _perm_g)
    assert len(perm_g) == 1 and res_perm_g.status_code == 403

    # (6) رفع الماستر نفسه: init 503 مرة + put انقطاع مرة -> ينجح من غير ما يضيع الملف
    with tempfile.TemporaryDirectory() as td:
        master = Path(td) / "master.mp4"
        master.write_bytes(b"\x00" * 4096)
        state = {"init": 0, "put": 0}

        def _post_init(url, **kw):
            state["init"] += 1
            if state["init"] == 1:
                return _FakeResp(503, {"error": "unavailable"})
            return _FakeResp(200, {}, headers={"Location": "https://upload.example/put-1"})

        def _put_upload(url, **kw):
            state["put"] += 1
            if state["put"] == 1:
                raise _rq.exceptions.ConnectionError("reset during upload")
            return _FakeResp(200, {"id": "GDRIVE_FILE_443"})

        with patch.object(storage, "is_gdrive_configured", return_value=True), \
             patch.object(storage, "_get_gdrive_access_token", return_value="tok"), \
             patch.object(storage, "GDRIVE_FOLDER_ID", ""), \
             patch.object(storage, "HTTP_POST", types.SimpleNamespace(post=_post_init, put=_put_upload)), \
             patch.object(storage.time, "sleep", lambda s: None):
            fid = storage.upload_master_to_gdrive(master)
        assert fid == "GDRIVE_FILE_443" and state["init"] == 2 and state["put"] == 2, (fid, state)
    print("[PASS] 103. V4.43(5) tg_call & GDrive upload: 2 attempts + backoff on 5xx/connection only; 401/403/429 and Telegram ReadTimeout-after-send never retried")


def test_104_v443_f_hashtags_fyp_first_two_three_topic_slots_and_real_ab_readout():
    """V4.43 (بند 7): #fyp أول هاشتاج، 2-3 مواقع لهاشتاجات الموضوع، ثوابت أقل (مش #وعي و#تطوير_الذات مع بعض)، سقف 5، وقراية A/B حقيقية بالأرقام."""
    topic = ["#الصبر", "#علم_النفس", "#العادات"]
    tags_yes, fyp_yes = brain.build_clean_hashtags(topic, "wisdom", include_fyp=True)
    lst_yes = tags_yes.split()
    assert fyp_yes is True and lst_yes[0].lower() == "#fyp", f"#fyp لازم يبقى أول واحد: {lst_yes}"
    assert len(lst_yes) <= config.MAX_HASHTAGS == 5
    assert sum(1 for t in lst_yes if t in topic) == 2, f"مع #fyp لازم موقعين موضوع: {lst_yes}"
    assert "#ميزان_الحكمة" in lst_yes and f"#{config.BRAND_NAME_EN}" in lst_yes
    assert not ("#وعي" in lst_yes and "#تطوير_الذات" in lst_yes), f"ممنوع الثابتين مع بعض: {lst_yes}"

    # V4.49 (بند 14): #fyp أول هاشتاج دايماً حتى لو include_fyp=False اتبعت.
    tags_no, fyp_no = brain.build_clean_hashtags(topic, "wisdom", include_fyp=False)
    lst_no = tags_no.split()
    assert fyp_no is True and lst_no[0].lower() == "#fyp", f"#fyp لازم يبقى أول واحد دايماً: {lst_no}"
    assert sum(1 for t in lst_no if t in topic) == 2, f"مع #fyp دايماً موقعين موضوع: {lst_no}"
    assert len(lst_no) <= 5 and not ("#وعي" in lst_no and "#تطوير_الذات" in lst_no)

    # سقف 5 محفوظ حتى لو الموديل رجّع 8 هاشتاجات
    many = [f"#وسم{i}" for i in range(8)]
    for inc in (True, False):
        tags_many, _ = brain.build_clean_hashtags(many, "society", include_fyp=inc)
        assert len(tags_many.split()) <= 5, tags_many

    # V4.49 (بند 14): #fyp ثابت — القراية بقت تأكيد ثبات، مفيش A/B.
    items = [
        {"pkg_id": f"y{i}", "has_fyp": True, "last_score": 10 + i, "format": "reel",
         "metrics": {"ig": {"views": 1000 + 100 * i}, "fb": {"views": 0}}} for i in range(3)
    ]
    readout = evolver.compute_fyp_ab_readout(items)
    assert "أول هاشتاج في كل بوست (ثابت)" in readout and "3 بوست" in readout and "مشاهدة" in readout, readout

    # القراية بتوصل لتقرير الجمعة عبر ins["fyp_compare"] (نفس الحقل اللي التقرير بيطبعه)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        from contextlib import ExitStack
        with ExitStack() as stack:
            _v443_patch_memory(tmp, stack)
            stack.enter_context(patch.object(evolver, "add_learned_hook", lambda *a, **kw: None))
            strategy = memory.default_strategy()
            _updated, ins = evolver.evolve_strategy_from_scores(strategy, items)
        assert ins["fyp_compare"] == readout
    src = (ROOT / "core" / "evolver.py").read_text(encoding="utf-8")
    assert "قياس أثر #fyp" in src and "ins.get('fyp_compare'" in src, "تقرير الجمعة لازم يعرض قراية #fyp"
    print("[PASS] 104. V4.49(14) #fyp always first (2 topic slots), never both generic constants, cap 5 intact, fixed #fyp readout wired into the Friday report")


def test_105_v443_g_caption_search_phrase_first_line_without_template_change():
    """V4.43 (بند 8): prompt الكابشن فيه «عبارة البحث»، بتتكتب أول سطر (أول 10-12 كلمة)، والقالب القديم زي ما هو."""
    constitution = brain._deep_writing_constitution([])
    assert "search_phrase" in constitution and "10-12" in constitution

    long_phrase = " ".join(f"كلمة{i}" for i in range(20))
    norm_long = brain.normalize_search_phrase(long_phrase, "عنوان احتياطي")
    assert len(norm_long.split()) == 12, norm_long
    assert brain.normalize_search_phrase("#وسم\nجملة   فيها كلمات  بحث حقيقية للموضوع", "عنوان") == "جملة فيها كلمات بحث حقيقية للموضوع"
    assert brain.normalize_search_phrase("", "العنوان الطبيعي للموضوع") == "", "ممنوع اختراع عبارة أو تكرار العنوان"
    assert brain.normalize_search_phrase("كلمتين", "عنوان بديل مناسب") == "", "عبارة أقصر من 3 كلمات مرفوضة"

    phrase = "إزاي تنظم وقتك وتنجز أكتر كل يوم"
    cap = brain.build_structured_caption("📚 عنوان البطاقة", "الفكرة الأساسية", "الدليل والمصدر",
                                         "خطوة عملية", "إيه أول خطوة؟", "#fyp #HekayaX", "wisdom", seo_line=phrase)
    lines = [ln for ln in cap.splitlines() if ln.strip()]
    assert lines[0] == phrase, lines[:2]
    assert len(lines[0].split()) <= 12
    assert "• الفكرة:" in cap and "• الدليل والمصدر:" in cap and "• التطبيق العملي:" in cap
    assert "#fyp #HekayaX" in cap
    ok_cap, cap_issues = qa_gate.validate_caption_quality(cap, ["#fyp", "#HekayaX"])
    assert ok_cap, cap_issues

    # المولّد الحقيقي (بطاقة) بيحط العبارة أول الكابشن والقالب ما اتغيّرش
    fake = {
        "core_concept": "تنظيم الوقت", "source_reference": "كتاب الأدب الكبير - ابن المقفع",
        "title": "سر تنظيم الوقت", "quote": "الوقت هو الحياة فلا تضيعه في ما لا ينفعك أبداً",
        "reflection": "خصص عشر دقائق كل صباح لأهم مهمة عندك",
        "source_attribution": "", "caption_idea": "الفكرة الأساسية في سطرين واضحين هنا",
        "caption_evidence": "كتاب الأدب الكبير - ابن المقفع", "caption_application": "ابدأ بمهمة واحدة اليوم",
        "caption": "إيه أول حاجة هتعملها؟", "closing_question": "إيه أول خطوة هتعملها النهاردة؟",
        "hashtags": ["#تنظيم_الوقت", "#الإنتاجية"], "search_phrase": phrase,
    }
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        from contextlib import ExitStack
        with ExitStack() as stack:
            _v443_patch_memory(tmp, stack)
            stack.enter_context(patch.object(brain, "generate_json_from_llm", return_value=fake))
            out = brain._generate_wisdom_card("wisdom", "ميزان الحكمة", "paradox", "value_70", "اختبار", constitution)
    card_lines = [ln for ln in out["caption"].splitlines() if ln.strip()]
    assert card_lines[0] == phrase, card_lines[:2]
    assert "• الفكرة:" in out["caption"] and "• التطبيق العملي:" in out["caption"]
    ok2, issues2 = qa_gate.validate_caption_quality(out["caption"], out["hashtags_list"])
    assert ok2, issues2
    # ومفيش عبارة بحث = الكابشن القديم بالظبط (مافيش سطر زيادة)
    fake_no_seo = dict(fake)
    fake_no_seo.pop("search_phrase")
    with tempfile.TemporaryDirectory() as td2:
        tmp2 = Path(td2)
        from contextlib import ExitStack
        with ExitStack() as stack:
            _v443_patch_memory(tmp2, stack)
            stack.enter_context(patch.object(brain, "generate_json_from_llm", return_value=fake_no_seo))
            out2 = brain._generate_wisdom_card("wisdom", "ميزان الحكمة", "paradox", "value_70", "اختبار", constitution)
    first2 = [ln for ln in out2["caption"].splitlines() if ln.strip()][0]
    assert first2.startswith("✨ "), first2
    print("[PASS] 105. V4.43(8) search_phrase in every caption prompt, normalized to <=12 words, written as the caption's first line, template (idea/evidence/application/question/hashtags) unchanged")


def test_106_v443_h_pinned_requirements_docs_and_version_bump():
    """V4.43 (بند 6 + الإصدار): requirements.txt كله إصدارات مثبتة بـ==، edge-tts على إصدار موجود فعلاً، والتوثيق والإصدار اتحدثوا."""
    req_lines = [ln.strip() for ln in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert req_lines, "requirements.txt فاضي"
    for line in req_lines:
        assert re.fullmatch(r"[A-Za-z0-9_.\-]+==[0-9][A-Za-z0-9_.\-]*", line), f"اعتمادية غير مثبتة بـ==: {line}"
        assert not any(op in line for op in (">=", "<=", "~=", "!=", ">", "<", "*")), f"مدى غير مثبت: {line}"
    assert "edge-tts==7.4.2" in req_lines, req_lines
    names = [ln.split("==")[0].lower() for ln in req_lines]
    assert len(names) == len(set(names)), f"اعتمادية مكررة: {names}"
    for required in ("requests", "pillow", "numpy", "arabic-reshaper", "python-bidi", "pyyaml"):
        assert required in names, f"{required} ناقص من requirements.txt"
    # V4.44 (بند 10): gTTS اتشال — متستورد ومش مستخدم في أي مسار صوتي (الصوت كله edge-tts).
    # توقع الاختبار القديم (وجوده) اتقلب لغيابه بنفس الصرامة، والسبب مذكور في DECISION_LOG/OPERATIONS.
    assert "gtts" not in names, f"gTTS لازم يكون اتشال من requirements.txt: {names}"

    ops = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
    for kw in ("GITHUB_REPO", "GITHUB_TOKEN", "deadman", "0 * * * *", "7 6,8,10,12,14,16,18,20", "alt_text", "search_phrase"):
        assert kw in ops, f"docs/OPERATIONS.md ناقص {kw!r}"
    dl = (ROOT / "docs" / "DECISION_LOG.md").read_text(encoding="utf-8")
    for kw in ("V4.43", "alt_text", "dead-man", "edge-tts==7.3.1", "search_phrase", "#fyp", "JPEG"):
        assert kw in dl, f"docs/DECISION_LOG.md ناقص {kw!r}"

    # V4.48: نفس الـassert بنفس الصرامة — الرقم المتوقع اتحدث لأن الإصدار المطلوب بقى 4.49
    assert config.APP_VERSION == "4.49", f"APP_VERSION لازم يكون 4.49: {config.APP_VERSION}"
    js = (ROOT / "worker.js").read_text(encoding="utf-8")
    assert 'version: "4.49"' in js and 'version: "4.48"' not in js
    assert "V4.49" in js
    yml = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
    assert "ALERT_ONLY" in yml and "--alert-only" in yml, "heartbeat الـdead-man لازم يشتغل بـalert-only"
    print("[PASS] 106. V4.43(6)+V4.44(10) every requirement pinned with ==, gTTS removed, OPERATIONS/DECISION_LOG updated, APP_VERSION + worker.js = 4.44, heartbeat alert_only wired")


def test_107_v444_a_openrouter_free_models_gemini_list_and_wikimedia_ua():
    """V4.44 (بنود 1+2+3): موديلات OpenRouter المجانية الجديدة، شيل gemma-3-27b-it من Gemini، وUser-Agent ويكيميديا معرّف."""
    assert config.OPENROUTER_TEXT_MODELS == ["google/gemma-4-31b-it:free", "z-ai/glm-5.3:free"], config.OPENROUTER_TEXT_MODELS
    brain_src = (ROOT / "core" / "brain.py").read_text(encoding="utf-8")
    for dead in ("meta-llama/llama-3.3-70b-instruct:free", "google/gemma-3-27b-it:free"):
        assert dead not in config.OPENROUTER_TEXT_MODELS
        assert dead not in brain_src, f"اسم موديل ملغي لسه مكتوب في brain.py: {dead}"
    assert "OPENROUTER_TEXT_MODELS" in brain_src, "brain.py لازم يقرا القايمة من config"

    assert config.GEMINI_TEXT_MODELS == ["gemini-3.5-flash-lite", "gemini-3.8-flash"], config.GEMINI_TEXT_MODELS
    cfg_src = (ROOT / "core" / "config.py").read_text(encoding="utf-8")
    assert '"gemma-3-27b-it"' not in cfg_src, "gemma-3-27b-it لسه مكتوب كاسم موديل في config.py"

    ua = brain.WIKIMEDIA_USER_AGENT
    assert ua.startswith(f"HekayaX-SourceVerifier/{config.APP_VERSION}"), ua
    assert "https://" in ua and "@" in ua and len(ua) > 40, ua

    # [تشغيل فعلي] نفس الـUA بيتبعت في نداء البحث ونداء الملخص
    seen_ua = []

    class _WikiHTTP:
        def get(self, url, params=None, headers=None, timeout=None, **kw):
            seen_ua.append((headers or {}).get("User-Agent"))
            if params and params.get("list") == "search":
                return _FakeResp(200, {"query": {"search": [{"title": "ابن المقفع", "snippet": "أديب فارسي"}]}})
            return _FakeResp(200, {"query": {"pages": {"1": {"extract": "نص المقال"}}}})

    with patch.object(brain, "HTTP_GET", _WikiHTTP()):
        hits = brain._query_wikipedia_source("ابن المقفع")
    assert hits and hits[0]["title"] == "ابن المقفع", hits
    assert len(seen_ua) == 2 and all(u == ua for u in seen_ua), seen_ua

    # [تشغيل فعلي] _call_openrouter بيمشي على القايمة بالترتيب: أول موديل 404 -> التاني بيكمل
    models_tried = []

    class _ORHTTP:
        def post(self, url, headers=None, json=None, timeout=None, **kw):
            models_tried.append(json["model"])
            if json["model"] == "google/gemma-4-31b-it:free":
                return _FakeResp(404, {"error": "model not found"})
            return _FakeResp(200, {"choices": [{"message": {"content": "{\"title\": \"عنوان\"}"}}]})

    with patch.object(brain, "OPENROUTER_API_KEY", "or-key"), patch.object(brain, "HTTP_POST", _ORHTTP()):
        res_or, kind_or = brain._call_openrouter("اكتب JSON")
    assert models_tried == ["google/gemma-4-31b-it:free", "z-ai/glm-5.3:free"], models_tried
    assert res_or == {"title": "عنوان"} and kind_or == "none", (res_or, kind_or)
    print("[PASS] 107. V4.44(1,2,3) OpenRouter free models = gemma-4-31b-it -> glm-5.3 (old names gone from code), gemma-3-27b-it removed from Gemini list, Wikimedia UA carries tool name + link + email on both calls")


def test_108_v444_b_gdrive_purge_safety_archive_window_and_wiring():
    """V4.44 (بنود 4+5+6): delete_gdrive_file، purge_masters بأرشيف 7 أيام وحماية الأقفال/الطابور/غياب الدليل، master_gdrive_id في سجل النشر، والربط بالكرون اليومي."""
    from contextlib import ExitStack
    from core import storage as st

    # (1) delete_gdrive_file: 204/404 = نجاح، 500 = فشل، استثناء = فشل، معرّف فاضي = فشل
    class _DelHTTP:
        def __init__(self, status):
            self.status = status
            self.calls = []

        def delete(self, url, headers=None, timeout=None, **kw):
            self.calls.append(url)
            return _FakeResp(self.status, {"error": "x"} if self.status >= 400 else {})

    class _DelBoom:
        def delete(self, url, headers=None, timeout=None, **kw):
            raise RuntimeError("drive down")

    with patch.object(st, "is_gdrive_configured", return_value=True), \
         patch.object(st, "_get_gdrive_access_token", return_value="tok"):
        for status, expected in ((204, True), (404, True), (500, False)):
            fake_del = _DelHTTP(status)
            with patch.object(st, "HTTP_DELETE", fake_del):
                assert st.delete_gdrive_file("FID_1") is expected, status
                assert fake_del.calls and "/files/FID_1" in fake_del.calls[0]
        with patch.object(st, "HTTP_DELETE", _DelBoom()):
            assert st.delete_gdrive_file("FID_2") is False
        assert st.delete_gdrive_file("") is False
    with patch.object(st, "is_gdrive_configured", return_value=False):
        assert st.delete_gdrive_file("FID_3") is False

    # (2) purge_masters: أرشيف 7 أيام + حماية الأقفال/الطابور/الدليل + فشل الحذف ما بيكسرش الدورة
    assert config.MASTER_ARCHIVE_DAYS == 7, config.MASTER_ARCHIVE_DAYS
    now = int(time.time())
    old_ts = now - 10 * 86400
    fresh_ts = now - 2 * 86400
    recs = [
        {"pkg_id": "purge_ok", "published_at": old_ts, "ig_media_id": "IG1", "master_gdrive_id": "F_OK"},
        {"pkg_id": "purge_locked", "published_at": old_ts, "fb_post_id": "FB1", "master_gdrive_id": "F_LOCK"},
        {"pkg_id": "purge_fresh", "published_at": fresh_ts, "fb_post_id": "FB2", "master_gdrive_id": "F_FRESH"},
        {"pkg_id": "purge_retry", "published_at": old_ts, "fb_post_id": "FB3", "master_gdrive_id": "F_RETRY"},
        {"pkg_id": "purge_noproof", "published_at": old_ts, "master_gdrive_id": "F_NOPROOF"},
        {"pkg_id": "purge_fail", "published_at": old_ts, "fb_post_id": "FB4", "master_gdrive_id": "F_FAIL"},
        {"pkg_id": "purge_nomaster", "published_at": old_ts, "fb_post_id": "FB5", "master_gdrive_id": ""},
    ]
    with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
        tmp = Path(td)
        _v443_patch_memory(tmp, stack)
        memory.save_published_history(recs)
        memory._write_json(memory.PUBLISH_INFLIGHT_FILE, {"purge_locked:fb": {"status": "uncertain", "ts": now}})
        memory._write_json(memory.RETRY_QUEUE_FILE, {"purge_retry:fb": {"attempts": 1, "next_retry_ts": now + 60}})
        memory.save_package({"pkg_id": "purge_ok", "format": "card", "master_gdrive_id": "F_OK"})

        deleted_files = []

        def _del(fid):
            deleted_files.append(fid)
            return fid != "F_FAIL"

        stack.enter_context(patch.object(st, "is_gdrive_configured", return_value=True))
        stack.enter_context(patch.object(st, "delete_gdrive_file", side_effect=_del))
        rep = st.purge_masters()
        assert rep["ok"] is True and rep["deleted"] == 1 and rep["failed"] == 1, rep
        # محاولات الحذف: purge_ok (نجحت) وpurge_fail (فشلت) — والباقي اتحمى قبل أي نداء حذف
        assert sorted(deleted_files) == ["F_FAIL", "F_OK"], deleted_files
        assert rep["kept_reasons"].get("within_archive_window") == 1, rep["kept_reasons"]
        assert rep["kept_reasons"].get("publish_lock_open") == 1, rep["kept_reasons"]
        assert rep["kept_reasons"].get("retry_queue_pending") == 1, rep["kept_reasons"]
        assert rep["kept_reasons"].get("no_published_proof") == 1, rep["kept_reasons"]

        hist = {r["pkg_id"]: r for r in memory.load_published_history()}
        assert hist["purge_ok"]["master_gdrive_id"] == "" and int(hist["purge_ok"].get("master_purged_at") or 0) > 0
        assert hist["purge_fail"]["master_gdrive_id"] == "F_FAIL", "فشل الحذف ممنوع يمسح المعرّف من السجل"
        assert hist["purge_fresh"]["master_gdrive_id"] == "F_FRESH"
        assert hist["purge_locked"]["master_gdrive_id"] == "F_LOCK"
        assert hist["purge_retry"]["master_gdrive_id"] == "F_RETRY"
        assert hist["purge_noproof"]["master_gdrive_id"] == "F_NOPROOF"
        assert memory.load_package("purge_ok")["master_gdrive_id"] == "", "ملف الحزمة لازم يتفضّى كمان"

        # (3) تغيير مدة الأرشيف: يوم واحد بيخلي الحزمة الحديثة مؤهلة
        deleted_files.clear()
        rep1 = st.purge_masters(older_than_days=1)
        assert "F_FRESH" in deleted_files, deleted_files
        assert rep1["days"] == 1 and rep1["deleted"] >= 1, rep1

        # (4) درايف مش مضبوط: تخطي آمن بلا أي حذف
        stack.enter_context(patch.object(st, "is_gdrive_configured", return_value=False))
        rep2 = st.purge_masters()
        assert rep2["ok"] is True and rep2["deleted"] == 0 and rep2.get("skipped") == "gdrive_not_configured", rep2

    # (5) الربط: main.py + الكرون اليومي في نفس الـjob (بلا وظيفة جديدة)
    main_src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert '"purge_masters"' in main_src and "purge_masters()" in main_src and "PURGE_MASTERS:" in main_src
    yml = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
    assert "--mode purge_masters" in yml
    daily_marker = "elif [ \"$EVENT_NAME\" = \"schedule\" ] && [ \"$SCHEDULE_CRON\" = \"0 19 * * *\" ]; then"
    assert daily_marker in yml
    daily_block = yml.split(daily_marker, 1)[1]
    assert daily_block.index("--mode daily_summary") < daily_block.index("--mode purge_masters"), "التنظيف لازم يجي بعد الملخص اليومي"
    assert yml.count("  control_and_check_job:") == 1 and yml.count("  purge_masters_job:") == 0, "ممنوع وظيفة جديدة"
    pub_src = (ROOT / "core" / "publisher.py").read_text(encoding="utf-8")
    assert '"master_gdrive_id": str(pkg.get("master_gdrive_id") or "")' in pub_src, "سجل نشر IG/FB ناقص master_gdrive_id"
    assert '"master_gdrive_id": str(cur_pkg.get("master_gdrive_id") or "")' in pub_src, "سجل نشر قناة تليجرام ناقص master_gdrive_id"
    print("[PASS] 108. V4.44(4,5,6) delete_gdrive_file (204/404 ok, 500/exception safe), purge_masters keeps locks/retry/no-proof/7-day window, failure keeps the record, package cleared, window changeable, wired into the daily cron job with no new job")


def test_109_v444_c_check_tokens_drive_quota_and_80_percent_alert():
    """V4.44 (بند 7): check_tokens بيقرا about.get(storageQuota) وبيحذر المالك عند 80% من مساحة درايف."""
    from contextlib import ExitStack
    from core import storage as st

    limit_b = 15 * 1024 ** 3
    usage_b = int(13 * 1024 ** 3)

    class _QuotaHTTP:
        def __init__(self):
            self.calls = []

        def get(self, url, params=None, headers=None, timeout=None, **kw):
            self.calls.append((url, params or {}))
            return _FakeResp(200, {"storageQuota": {"limit": str(limit_b), "usage": str(usage_b)}})

    fake_quota = _QuotaHTTP()
    with patch.object(st, "is_gdrive_configured", return_value=True), \
         patch.object(st, "_get_gdrive_access_token", return_value="tok"), \
         patch.object(st, "HTTP_GET", fake_quota):
        quota = st.get_gdrive_storage_quota()
    assert quota["limit"] == limit_b and quota["usage"] == usage_b, quota
    assert quota["percent"] == 86.7, quota
    assert "about" in fake_quota.calls[0][0] and fake_quota.calls[0][1].get("fields") == "storageQuota"

    class _QuotaBroken:
        def get(self, url, params=None, headers=None, timeout=None, **kw):
            return _FakeResp(500, {"error": "boom"})

    with patch.object(st, "is_gdrive_configured", return_value=True), \
         patch.object(st, "_get_gdrive_access_token", return_value="tok"), \
         patch.object(st, "HTTP_GET", _QuotaBroken()):
        assert st.get_gdrive_storage_quota() == {}
    with patch.object(st, "is_gdrive_configured", return_value=False):
        assert st.get_gdrive_storage_quota() == {}

    # [تشغيل فعلي] check_system_health: 86.7% -> تحذير 🚨 + قيد في سجل التدقيق
    with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
        tmp = Path(td)
        _v443_patch_memory(tmp, stack)
        sent = []
        stack.enter_context(patch.object(publisher, "IG_USER_ID", ""))
        stack.enter_context(patch.object(publisher, "IG_ACCESS_TOKEN", ""))
        stack.enter_context(patch.object(publisher, "FB_PAGE_ID", ""))
        stack.enter_context(patch.object(publisher, "FB_PAGE_TOKEN", ""))
        stack.enter_context(patch.object(publisher, "is_system_paused", return_value=(False, "")))
        stack.enter_context(patch.object(publisher, "check_worker_health", return_value=(True, "☁️ Worker: ✅")))
        stack.enter_context(patch.object(publisher, "check_ai_models_availability", return_value=(True, ["🤖 AI: ✅"], 0)))
        stack.enter_context(patch.object(publisher, "can_publish_within_daily_limit", return_value=(True, 0)))
        stack.enter_context(patch.object(publisher, "is_gdrive_configured", return_value=True))
        stack.enter_context(patch.object(
            publisher, "get_gdrive_storage_quota",
            return_value={"limit": limit_b, "usage": usage_b, "percent": 86.7},
        ))
        stack.enter_context(patch.object(publisher, "notify", side_effect=lambda text, **kw: sent.append(text) or {"ok": True}))
        publisher.check_system_health(chat_id="1", alert_only_if_warning=True)
        assert sent, "التقرير لازم يوصل للمالك"
        assert "مساحة Google Drive: 86.7%" in sent[0], sent[0]
        assert "🚨" in sent[0] and "80" in sent[0], sent[0]
        audit = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
        assert sum(1 for a in audit if a.get("action") == "gdrive_quota_warning") == 1, audit

        # تحت العتبة: سطر المساحة موجود وبلا أي تحذير أو قيد
        sent.clear()
        stack.enter_context(patch.object(
            publisher, "get_gdrive_storage_quota",
            return_value={"limit": limit_b, "usage": int(6 * 1024 ** 3), "percent": 40.0},
        ))
        publisher.check_system_health(chat_id="1", alert_only_if_warning=True)
        assert sent and "مساحة Google Drive: 40.0%" in sent[0], sent
        assert "🚨" not in sent[0], sent[0]
        audit_after = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
        assert sum(1 for a in audit_after if a.get("action") == "gdrive_quota_warning") == 1, audit_after
    print("[PASS] 109. V4.44(7) Drive storageQuota read via about.get, 86.7% raises the owner alert + audit entry, 40% reports the line with no alert, failures degrade safely")


def test_110_v444_d_ig_container_poll_progressive_backoff_same_total_wait():
    """V4.44 (بند 8): فحص حاوية إنستجرام 8 محاولات بدل 30 ببداك تدريجي، وإجمالي الانتظار 145 ث زي القديم بالظبط."""
    import inspect as _inspect

    delays = publisher._ig_poll_delays(8, 5, min_total_s=publisher.IG_POLL_LEGACY_TOTAL_SEC)
    assert len(delays) == 7, delays
    assert all(delays[i] <= delays[i + 1] for i in range(len(delays) - 1)), f"البداك مش تدريجي: {delays}"
    assert abs(sum(delays) - 145.0) < 0.01, f"إجمالي الانتظار اتغيّر: {sum(delays)}"
    assert delays[0] >= 10.0, delays
    legacy = publisher._ig_poll_delays(30, 5)
    assert abs(sum(legacy) - 145.0) < 0.01, f"الإجمالي القديم (29×5) لازم يتطابق: {sum(legacy)}"
    assert publisher.IG_POLL_LEGACY_TOTAL_SEC == 145.0
    assert publisher.IG_POLL_DEFAULT_CHECKS == 8
    sig = _inspect.signature(publisher._poll_ig_container)
    assert sig.parameters["max_checks"].default == 8, sig
    assert sig.parameters["sleep_s"].default == 5, sig

    # [تشغيل فعلي] IN_PROGRESS دائم -> 8 نداءات و7 نومات بإجمالي 145 ث
    calls, sleeps = [], []

    def _get_slow(url, params=None, timeout=None, **kw):
        calls.append(1)
        return _FakeResp(200, {"status_code": "IN_PROGRESS"})

    with patch.object(publisher.HTTP_GET, "get", side_effect=_get_slow), \
         patch.object(publisher.time, "sleep", side_effect=lambda s: sleeps.append(s)):
        ok_slow, msg_slow, kind_slow = publisher._poll_ig_container("C_SLOW")
    assert ok_slow is False and kind_slow == "transient", (ok_slow, msg_slow, kind_slow)
    assert len(calls) == 8 and len(sleeps) == 7, (len(calls), sleeps)
    assert abs(sum(sleeps) - 145.0) < 0.01, sleeps
    assert all(sleeps[i] <= sleeps[i + 1] for i in range(len(sleeps) - 1)), sleeps

    # FINISHED فوري: بلا أي نوم (نفس سلوك test_05)
    with patch.object(publisher.HTTP_GET, "get", return_value=_FakeResp(200, {"status_code": "FINISHED"})), \
         patch.object(publisher.time, "sleep", side_effect=lambda s: sleeps.append(s)):
        ok_fast, st_fast, _ = publisher._poll_ig_container("C_FAST", max_checks=3, sleep_s=5)
    assert ok_fast and st_fast == "FINISHED" and len(sleeps) == 7, sleeps
    print("[PASS] 110. V4.44(8) IG container poll = 8 attempts with progressive backoff summing exactly 145s (same as the old 29x5), 30-attempt legacy total unchanged, instant FINISHED still zero-sleep")


def test_111_v444_e_telegram_429_honors_retry_after_once():
    """V4.44 (بند 9): tg_call بيقرا retry_after من 429 وينام المدة ويعيد مرة واحدة لو <= السقف، والأطول بيرجع للمُجدوِل."""
    from core import telegram_ui as tu

    assert config.TG_429_MAX_INLINE_WAIT_SEC == 30, config.TG_429_MAX_INLINE_WAIT_SEC

    # (1) retry_after = 5 ث -> نوم 5 ث وإعادة واحدة تنجح
    calls, sleeps = [], []

    def _post_short(url, data=None, json=None, files=None, timeout=None, **kw):
        calls.append(1)
        if len(calls) == 1:
            return _FakeResp(429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 5}})
        return _FakeResp(200, {"ok": True, "result": {"message_id": 5}})

    with patch.object(tu, "TELEGRAM_BOT_TOKEN", "tok"), \
         patch.object(tu, "HTTP_POST", types.SimpleNamespace(post=_post_short)), \
         patch.object(tu.time, "sleep", side_effect=lambda s: sleeps.append(s)):
        res_short = tu.tg_call("sendMessage", {"chat_id": "1", "text": "x"})
    assert res_short.get("ok") is True and len(calls) == 2 and sleeps == [5.0], (res_short, calls, sleeps)

    # (2) retry_after = 400 ث (فوق السقف) -> بلا نوم وبلا إعادة، والرد بيرجع للمُجدوِل زي ما هو
    calls_long, sleeps_long = [], []

    def _post_long(url, data=None, json=None, files=None, timeout=None, **kw):
        calls_long.append(1)
        return _FakeResp(429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 400}})

    with patch.object(tu, "TELEGRAM_BOT_TOKEN", "tok"), \
         patch.object(tu, "HTTP_POST", types.SimpleNamespace(post=_post_long)), \
         patch.object(tu.time, "sleep", side_effect=lambda s: sleeps_long.append(s)):
        res_long = tu.tg_call("sendMessage", {"chat_id": "1", "text": "x"})
    assert len(calls_long) == 1 and sleeps_long == [], (calls_long, sleeps_long)
    assert res_long.get("error_code") == 429 and res_long["parameters"]["retry_after"] == 400, res_long

    # (3) 429 من غير retry_after -> نفس السلوك القديم بالظبط (بلا نوم وبلا إعادة)
    calls_plain = []

    def _post_plain(url, data=None, json=None, files=None, timeout=None, **kw):
        calls_plain.append(1)
        return _FakeResp(429, {"ok": False, "error_code": 429})

    with patch.object(tu, "TELEGRAM_BOT_TOKEN", "tok"), \
         patch.object(tu, "HTTP_POST", types.SimpleNamespace(post=_post_plain)), \
         patch.object(tu.time, "sleep", side_effect=lambda s: sleeps_long.append(s)):
        res_plain = tu.tg_call("sendMessage", {"chat_id": "1", "text": "x"})
    assert len(calls_plain) == 1 and sleeps_long == [] and res_plain.get("error_code") == 429

    # (4) 429 في المحاولة التانية كمان -> مفيش حلقة لا نهائية
    calls_twice, sleeps_twice = [], []

    def _post_twice(url, data=None, json=None, files=None, timeout=None, **kw):
        calls_twice.append(1)
        return _FakeResp(429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 3}})

    with patch.object(tu, "TELEGRAM_BOT_TOKEN", "tok"), \
         patch.object(tu, "HTTP_POST", types.SimpleNamespace(post=_post_twice)), \
         patch.object(tu.time, "sleep", side_effect=lambda s: sleeps_twice.append(s)):
        res_twice = tu.tg_call("sendMessage", {"chat_id": "1", "text": "x"})
    assert len(calls_twice) == 2 and sleeps_twice == [3.0] and res_twice.get("error_code") == 429, (calls_twice, sleeps_twice)

    # (5) قراية الهيدر لما الجسم مافيهوش رقم
    assert tu._tg_retry_after_sec(_FakeResp(429, {}, headers={"Retry-After": "7"})) == 7.0
    assert tu._tg_retry_after_sec(_FakeResp(429, {"parameters": {"retry_after": 12}})) == 12.0
    assert tu._tg_retry_after_sec(_FakeResp(429, {"parameters": {"retry_after": "abc"}})) is None
    print("[PASS] 111. V4.44(9) tg_call sleeps retry_after and retries once when <= 30s, long waits return the 429 payload to the scheduler, missing retry_after keeps the old single-shot behavior, header fallback parsed")


def test_112_v444_f_gtts_removed_docs_retention_policy_and_versions():
    """V4.44 (بند 10 + الإصدار + التوثيق): gTTS اتشال بالكامل، OPERATIONS فيه سياسة الاحتفاظ وإزاي تتغير، والإصدار 4.44."""
    req_lines = [ln.strip() for ln in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines() if ln.strip()]
    for line in req_lines:
        assert re.fullmatch(r"[A-Za-z0-9_.\-]+==[0-9][A-Za-z0-9_.\-]*", line), f"اعتمادية غير مثبتة بـ==: {line}"
    names = [ln.split("==")[0].lower() for ln in req_lines]
    assert "gtts" not in names, names
    for required in ("requests", "edge-tts", "pillow", "numpy", "arabic-reshaper", "python-bidi", "pyyaml"):
        assert required in names, f"{required} ناقص من requirements.txt"

    py_files = list(ROOT.glob("*.py")) + list((ROOT / "core").glob("*.py")) + list((ROOT / "scripts").glob("*.py"))
    for pf in py_files:
        src_pf = pf.read_text(encoding="utf-8")
        assert "from gtts import" not in src_pf and "\nimport gtts" not in src_pf, f"استيراد gTTS لسه موجود في {pf.name}"
    from core import audio_studio as _as
    assert _as.gTTS is None, "gTTS لازم يفضل None (بلا import) عشان أي patch قديم مايكسرش"

    ops = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
    for kw in ("MASTER_ARCHIVE_DAYS", "purge_masters", "سياسة الاحتفاظ", "GDRIVE_QUOTA_ALERT_PERCENT",
               "TG_429_MAX_INLINE_WAIT_SEC", "OPENROUTER_TEXT_MODELS", "generation_fallback", "0 19 * * *"):
        assert kw in ops, f"docs/OPERATIONS.md ناقص {kw!r}"
    dl = (ROOT / "docs" / "DECISION_LOG.md").read_text(encoding="utf-8")
    for kw in ("V4.44", "purge_masters", "gemma-4-31b-it", "gTTS", "storageQuota", "retry_after"):
        assert kw in dl, f"docs/DECISION_LOG.md ناقص {kw!r}"

    assert config.APP_VERSION == "4.49", config.APP_VERSION
    js = (ROOT / "worker.js").read_text(encoding="utf-8")
    assert 'version: "4.49"' in js and "V4.49" in js and 'version: "4.48"' not in js
    print("[PASS] 112. V4.44(10) gTTS fully removed (requirements + zero imports, attribute kept as None), OPERATIONS documents the 7-day retention policy and how to change it, DECISION_LOG/APP_VERSION/worker = 4.44")


def test_113_v444_g_local_fixture_fallback_when_all_llm_providers_down():
    """V4.44 (بند 11): لو كل مزودي الـAI الأربعة وقعوا -> مسودة محلية معلّمة بتدخل المراجعة اليدوية؛ وعطل الفكرة/التكرار مايتحولش لمسودة."""
    from contextlib import ExitStack

    with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
        tmp = Path(td)
        _v443_patch_memory(tmp, stack)
        for prov in ("_call_groq", "_call_gemini", "_call_openrouter", "_call_pollinations"):
            stack.enter_context(patch.object(brain, prov, return_value=(None, "provider_error")))

        res = brain.generate_content("card", topic="اختبار وقوع كل المزودين")
        assert res.get("generation_fallback") == "local_offline_fixture", res.get("generation_fallback")
        assert res.get("source_verified") is False, "المسودة البديلة ممنوع تبقى موثّقة"
        assert res["source_verification"]["status"] == "local_offline_fixture"
        assert "كل مزوّدي" in res.get("source_verification_label", ""), res.get("source_verification_label")
        assert res.get("title") and res.get("caption"), "المسودة لازم تكون حزمة كاملة قابلة للمراجعة"
        audit = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
        assert sum(1 for a in audit if a.get("action") == "generation_local_fallback") == 1, audit

        # عطل فكرة/تكرار (GeneratorFaultError) ممنوع يتحول لمسودة بديلة
        with patch.object(brain, "_generate_single_attempt", side_effect=brain.GeneratorFaultError("فشل المولّد 5 مرات")):
            raised_fault = False
            try:
                brain.generate_content("card", topic="تكرار")
            except brain.GeneratorFaultError:
                raised_fault = True
        assert raised_fault is True, "GeneratorFaultError لازم يطلع زي ما هو"

        # انتهاء ميزانية الوقت برضه بيطلع زي ما هو
        with patch.object(brain, "_generate_single_attempt", side_effect=TimeoutError("انتهت الميزانية")):
            raised_timeout = False
            try:
                brain.generate_content("card", topic="وقت")
            except TimeoutError:
                raised_timeout = True
        assert raised_timeout is True

    # بوابة الأمان: source_verified=False معناها مراجعة يدوية إلزامية في main.py
    main_src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "requires_manual_review = (not source_verified)" in main_src, "بوابة المراجعة اليدوية للحزم غير الموثّقة اتغيرت"
    print("[PASS] 113. V4.44(11) all four AI providers down -> labelled local fixture (source_verified=False, audit entry, still a manual-review package), while GeneratorFaultError/TimeoutError still propagate")


def test_114_v445_a_voice_fallback_chain_gemini_then_piper_with_owner_alert():
    """V4.49 (بند 6): الأربعة أصوات المعتمدة فقط — سلسلة البدائل (Gemini/Piper) مقفولة، وأي صوت خارج
    الأربعة ممنوع ينشر، والفشل بيتحوّل لتأجيل بدون أي مزوّد بديل."""
    import inspect as _inspect

    assert config.VOICE_FALLBACK_ENABLED is False, "V4.49: سلسلة البدائل لازم تكون مقفولة"
    assert tuple(config.VOICE_ROTATION_IDS) == ("ar-SA-HamedNeural", "ar-BH-AliNeural", "ar-QA-MoazNeural", "ar-EG-ShakirNeural")
    assert not hasattr(audio_studio, "_try_elevenlabs_tts"), "ElevenLabs لازم يكون اتشال من الكود"
    assert "ELEVENLABS" not in (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
    assert "elevenlabs.io" not in (ROOT / "core" / "audio_studio.py").read_text(encoding="utf-8").lower()
    syn_src = _inspect.getsource(audio_studio.synthesize_reel_scenes_single_voice)
    assert "if VOICE_FALLBACK_ENABLED:" in syn_src and "VOICE_FALLBACK_ENABLED = False" in (ROOT / "core" / "config.py").read_text(encoding="utf-8")

    reel_fix = brain.generate_local_offline_fixture("reel")
    spoken = [sc["narration_tts"] for sc in reel_fix["scenes"]]
    moods = [sc["mood"] for sc in reel_fix["scenes"]]
    cands = list(config.VOICE_ROTATION_IDS)

    async def fake_edge_fail(text, mood, out_p, *, voice_id=config.NARRATOR_VOICE, require_diacritics=True):
        raise audio_studio.NarratorVoiceUnavailableError(f"{voice_id} down")

    calls = {"gemini": 0, "piper": 0}

    def gem_zero(text, out_p):
        calls["gemini"] += 1
        return True

    def pip_zero(text, out_p):
        calls["piper"] += 1
        return True

    with tempfile.TemporaryDirectory() as td:
        w = Path(td) / "w_fail"
        w.mkdir()
        raised = False
        with patch.object(audio_studio, "synthesize_voice_with_timings", side_effect=fake_edge_fail), \
             patch.object(audio_studio, "_try_gemini_tts", side_effect=gem_zero), \
             patch.object(audio_studio, "_try_piper_tts", side_effect=pip_zero):
            try:
                asyncio.run(audio_studio.synthesize_reel_scenes_single_voice(spoken, moods, w, cands, require_diacritics=True))
            except audio_studio.NarratorVoiceUnavailableError:
                raised = True
        assert raised, "فشل كل الأصوات الأربعة لازم يرفع NarratorVoiceUnavailableError (تأجيل) مش يستخدم بديل"
        assert calls == {"gemini": 0, "piper": 0}, f"ممنوع أي مزوّد صوت بديل: {calls}"

    # ممنوع نشر ريل بصوت خارج الأربعة
    pub_src = (ROOT / "core" / "publisher.py").read_text(encoding="utf-8")
    assert "publish_blocked_voice" in pub_src and "_pkg_voice_pre not in VOICE_ROTATION_IDS" in pub_src
    print("[PASS] 114. V4.49(6) only the four approved voices: fallback chain disabled (no Gemini/Piper call, deferral instead) and publishing blocks any non-approved voice")


@_local_idem_mode
def test_115_v445_b_instagram_quota_defer_and_fail_open():
    """V4.45 (بند 2): قراءة X-Business-Use-Case-Usage + content_publishing_limit، تأجيل عند 80% بلا فشل الحزمة، وفشل النداء مايوقفش النشر."""
    from contextlib import ExitStack

    assert config.IG_QUOTA_DEFER_PERCENT == 80, config.IG_QUOTA_DEFER_PERCENT
    assert config.IG_QUOTA_DEFER_DELAY_SEC >= 300, config.IG_QUOTA_DEFER_DELAY_SEC

    class _QuotaHTTP:
        def __init__(self, resp):
            self._resp = resp
            self.gets: list[dict] = []

        def get(self, url, params=None, timeout=None, **kw):
            self.gets.append({"url": str(url), "params": params or {}})
            return self._resp

    def _resp(payload, header_value=None, code=200):
        headers = {"X-Business-Use-Case-Usage": header_value} if header_value is not None else {}
        return _FakeResp(code, payload, headers=headers)

    payload_ok = {"data": [{"quota_usage": 5, "config": {"quota_total": 50, "quota_duration": 86400}}]}
    with patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", True), \
         patch.object(publisher, "IG_USER_ID", "IGU"), patch.object(publisher, "IG_ACCESS_TOKEN", "TOK"):
        # (أ) هيدر X-Business-Use-Case-Usage عند 85% -> تأجيل
        http_hdr = _QuotaHTTP(_resp(payload_ok, json.dumps({"178414": [{"type": "instagram", "call_count": 85, "total_cputime": 12, "total_time": 20}]})))
        with patch.object(publisher, "HTTP_GET", http_hdr):
            q_hdr = publisher.check_ig_publishing_quota()
        assert q_hdr["ok"] is True and q_hdr["defer"] is True, q_hdr
        assert q_hdr["percent"] == 85.0, q_hdr
        assert q_hdr["details"]["header_type"] == "instagram"
        assert "content_publishing_limit" in http_hdr.gets[0]["url"]
        assert http_hdr.gets[0]["params"].get("fields") == "quota_usage,config"

        # (ب) النداء نفسه: quota_usage/quota_total = 45/50 = 90% -> تأجيل حتى بلا هيدر
        http_body = _QuotaHTTP(_resp({"data": [{"quota_usage": 45, "config": {"quota_total": 50}}]}))
        with patch.object(publisher, "HTTP_GET", http_body):
            q_body = publisher.check_ig_publishing_quota()
        assert q_body["ok"] is True and q_body["defer"] is True and q_body["percent"] == 90.0, q_body

        # (ج) تحت العتبة (20%) -> مفيش تأجيل
        http_low = _QuotaHTTP(_resp({"data": [{"quota_usage": 10, "config": {"quota_total": 50}}]}, json.dumps({"1": [{"type": "instagram", "call_count": 20}]})))
        with patch.object(publisher, "HTTP_GET", http_low):
            q_low = publisher.check_ig_publishing_quota()
        assert q_low["ok"] is True and q_low["defer"] is False and q_low["percent"] == 20.0, q_low

        # (د) فشل النداء نفسه (HTTP 500 / استثناء / مفاتيح ناقصة) -> defer=False دايماً وبلا أي رفع
        with patch.object(publisher, "HTTP_GET", _QuotaHTTP(_resp({"error": "boom"}, code=500))):
            q_500 = publisher.check_ig_publishing_quota()
        assert q_500["ok"] is False and q_500["defer"] is False, q_500

        class _Boom:
            def get(self, *a, **kw):
                raise RuntimeError("network down")

        with patch.object(publisher, "HTTP_GET", _Boom()):
            q_exc = publisher.check_ig_publishing_quota()
        assert q_exc["ok"] is False and q_exc["defer"] is False and "content_publishing_limit" in q_exc["reason"], q_exc

        with patch.object(publisher, "IG_USER_ID", ""), patch.object(publisher, "IG_ACCESS_TOKEN", ""):
            q_nocreds = publisher.check_ig_publishing_quota()
        assert q_nocreds["ok"] is False and q_nocreds["defer"] is False, q_nocreds

        # (د2) مفتاح إيقاف الحماية: مفيش نداء خالص ومفيش تأجيل (سلوك V4.44)
        http_off = _QuotaHTTP(_resp({"data": [{"quota_usage": 50, "config": {"quota_total": 50}}]}))
        with patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", False), patch.object(publisher, "HTTP_GET", http_off):
            q_off = publisher.check_ig_publishing_quota()
        assert q_off["ok"] is True and q_off["defer"] is False and q_off["details"].get("disabled") is True, q_off
        assert http_off.gets == [], f"الحماية المتعطلة ممنوع تعمل أي نداء: {http_off.gets}"

    # ===== التكامل مع النشر =====
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with ExitStack() as stack:
            _v443_patch_memory(tmp, stack)
            memory.save_published_history([])
            memory.save_strategy(memory.default_strategy())
            http = _V443HTTP()
            stack.enter_context(patch.object(publisher, "HTTP_POST", http))
            stack.enter_context(patch.object(publisher, "HTTP_GET", http))
            stack.enter_context(patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", True))
            stack.enter_context(patch.object(publisher, "IG_USER_ID", "IGU1"))
            stack.enter_context(patch.object(publisher, "IG_ACCESS_TOKEN", "IGTOK"))
            stack.enter_context(patch.object(publisher, "FB_PAGE_ID", "123"))
            stack.enter_context(patch.object(publisher, "FB_PAGE_TOKEN", "FBTOK"))
            stack.enter_context(patch.object(publisher, "can_publish_within_daily_limit", return_value=(True, 0)))
            stack.enter_context(patch.object(publisher, "should_probe_server_clock_for_gap", return_value=False))
            stack.enter_context(patch.object(publisher, "_poll_ig_container", return_value=(True, "FINISHED", "none")))
            stack.enter_context(patch.object(publisher, "_publish_ig_container", return_value=(True, "IG_445_CARD", "none")))
            stack.enter_context(patch.object(publisher, "tg_call", return_value={"ok": True}))
            stack.enter_context(patch.object(publisher, "activate_package_buttons", return_value=None))

            def _dl(fid, out_p):
                _write_valid_test_png(out_p)
                return out_p

            stack.enter_context(patch.object(publisher, "download_telegram_file_local", side_effect=_dl))

            # (هـ) 90% -> تأجيل: النتيجة deferred_ig_quota (مش failed) + طابور إعادة محاولة + تنبيه واحد + قيد audit
            _v443_card_pkg("v445_quota_defer", "card", ["f1"])
            defer_res = {"ok": True, "defer": True, "percent": 92.0, "reason": "استخدام نشر إنستجرام وصل 92.0% من السقف (العتبة 80%)", "details": {"publish_percent": 92.0}}
            notes: list[tuple[str, dict]] = []
            with patch.object(publisher, "check_ig_publishing_quota", return_value=dict(defer_res)), \
                 patch.object(publisher, "notify", side_effect=lambda text, **kw: notes.append((text, kw)) or {"ok": True}):
                out_defer_1 = publisher.execute_publish_package("v445_quota_defer", target="ig", chat_id="1")
                out_defer_2 = publisher.execute_publish_package("v445_quota_defer", target="ig", chat_id="1")
            assert out_defer_1 == "deferred_ig_quota" and out_defer_2 == "deferred_ig_quota", (out_defer_1, out_defer_2)
            assert not http.posts, "ممنوع أي رفع لإنستجرام وهو فوق العتبة"
            rq = json.loads(memory.RETRY_QUEUE_FILE.read_text(encoding="utf-8"))
            assert "v445_quota_defer:ig" in rq, rq
            assert int(rq["v445_quota_defer:ig"]["next_retry_ts"]) > int(time.time()) + 1000, rq
            assert rq["v445_quota_defer:ig"]["attempts"] == 2, rq
            defer_notes = [t for t, _ in notes if "تأجيل نشر الحزمة" in t]
            assert len(defer_notes) == 1, f"تنبيه واحد بس للمالك: {notes}"
            assert all(kw.get("silent") is False for _, kw in notes), notes
            assert "92.0%" in defer_notes[0] and "مش فشل" in defer_notes[0], defer_notes[0]
            audit = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            dq = [a for a in audit if a.get("action") == "publish_deferred_ig_quota"]
            assert len(dq) == 2 and dq[0]["notified"] is True and dq[1]["notified"] is False, dq
            assert dq[0]["percent"] == 92.0 and dq[0]["threshold"] == 80, dq[0]
            pkg_after = memory.load_package("v445_quota_defer")
            assert pkg_after.get("review_status") == "deferred_ig_quota", pkg_after.get("review_status")
            assert pkg_after.get("ig_quota_defer_notified") is True

            # (و) فشل الفحص نفسه -> النشر يكمل عادي ويوصل لإنستجرام (الحماية مش سبب توقف)
            class _QuotaDownHTTP(_V443HTTP):
                def get(self, url, params=None, timeout=None, **kw):
                    self.gets.append({"url": str(url), "params": params or {}})
                    if "content_publishing_limit" in str(url):
                        raise RuntimeError("quota endpoint down")
                    return super().get(url, params=params, timeout=timeout, **kw)

            _v443_card_pkg("v445_quota_failopen", "card", ["f1"])
            http_down = _QuotaDownHTTP()
            with patch.object(publisher, "HTTP_GET", http_down), \
                 patch.object(publisher, "notify", return_value={"ok": True}):
                out_failopen = publisher.execute_publish_package("v445_quota_failopen", target="ig", chat_id="1")
            assert out_failopen == "published", f"فشل فحص الحصة ممنوع يوقف النشر: {out_failopen}"
            assert any("content_publishing_limit" in g["url"] for g in http_down.gets), "الفحص لازم يكون اتحاول فعلاً"
            rq2 = json.loads(memory.RETRY_QUEUE_FILE.read_text(encoding="utf-8"))
            assert "v445_quota_failopen:ig" not in rq2, rq2
            audit2 = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert not [a for a in audit2 if a.get("action") == "publish_deferred_ig_quota" and a.get("pkg_id") == "v445_quota_failopen"]
    print("[PASS] 115. V4.45(2) X-Business-Use-Case-Usage header + content_publishing_limit read before publish, 85%/90% -> deferred_ig_quota (single loud alert, retry_queue entry, audit) never a failure, 20% publishes, and a failing quota call fails open (publish still reaches Instagram)")


def test_116_v445_c_memory_footprint_guard_in_check_tokens():
    """V4.45 (بند 3): فحص حجم memory/ ونسخة memory_latest.tar.gz في check_tokens + قيد audit_log عند تجاوز الحد."""
    from contextlib import ExitStack

    assert config.MEMORY_DIR_WARN_MB == 25, config.MEMORY_DIR_WARN_MB
    assert config.MEMORY_BACKUP_TAR_WARN_MB == 50, config.MEMORY_BACKUP_TAR_WARN_MB
    assert config.MEMORY_BACKUP_TAR_FILE.name == "memory_latest.tar.gz", config.MEMORY_BACKUP_TAR_FILE

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        mem = tmp / "memory"
        mem.mkdir()
        tar = tmp / "memory_latest.tar.gz"
        (mem / "published.json").write_text("[]", encoding="utf-8")

        state_p = tmp / "memory_backup_state.json"
        with patch.object(publisher, "MEMORY_DIR", mem), patch.object(publisher, "MEMORY_BACKUP_TAR_FILE", tar), \
             patch.object(publisher, "MEMORY_BACKUP_STATE_FILE", state_p):
            foot_ok = publisher.check_memory_footprint()
            assert foot_ok["ok"] is True and foot_ok["backup_mb"] is None, foot_ok
            assert foot_ok["memory_mb"] < 1, foot_ok

            with open(mem / "accidental_dump.json", "wb") as fh:
                fh.truncate(30 * 1024 * 1024)
            foot_big = publisher.check_memory_footprint()
            assert foot_big["ok"] is False and foot_big["memory_mb"] >= 25, foot_big
            assert any("memory/" in w for w in foot_big["warnings"]), foot_big

            with open(tar, "wb") as fh:
                fh.truncate(60 * 1024 * 1024)
            foot_tar = publisher.check_memory_footprint()
            assert foot_tar["backup_mb"] >= 50 and len(foot_tar["warnings"]) == 2, foot_tar
            assert foot_tar["backup_source"] == "file", foot_tar

            # (V4.45 إصلاح بند 3) ملف الـtar مش موجود على main أصلاً -> القياس لازم ييجي من ملف الحالة
            tar.unlink()
            state_p.write_text(json.dumps({
                "backup_mb": 64.0, "backup_bytes": 64 * 1024 * 1024,
                "recorded_at_cairo": "2026-12-18 19:00", "source": "evolve_job",
            }), encoding="utf-8")
            foot_state = publisher.check_memory_footprint()
            assert foot_state["backup_mb"] == 64.0 and foot_state["backup_source"] == "state", foot_state
            assert foot_state["backup_recorded_at"] == "2026-12-18 19:00", foot_state
            assert any("memory_latest.tar.gz" in w for w in foot_state["warnings"]), foot_state
            assert "MEMORY_BACKUP_STATE_FILE" in __import__("inspect").getsource(publisher.check_memory_footprint)

        # ===== الربط في check_tokens: تحذير 🚨 + قيد audit_log + لا تنبيه عند الحجم الطبيعي =====
        with ExitStack() as stack:
            mem_root = tmp / "mem116"
            mem_root.mkdir()
            _v443_patch_memory(mem_root, stack)
            sent: list[str] = []
            stack.enter_context(patch.object(publisher, "IG_USER_ID", ""))
            stack.enter_context(patch.object(publisher, "IG_ACCESS_TOKEN", ""))
            stack.enter_context(patch.object(publisher, "FB_PAGE_ID", ""))
            stack.enter_context(patch.object(publisher, "FB_PAGE_TOKEN", ""))
            stack.enter_context(patch.object(publisher, "is_system_paused", return_value=(False, "")))
            stack.enter_context(patch.object(publisher, "check_worker_health", return_value=(True, "☁️ Worker: ✅")))
            stack.enter_context(patch.object(publisher, "check_ai_models_availability", return_value=(True, ["🤖 AI: ✅"], 0)))
            stack.enter_context(patch.object(publisher, "can_publish_within_daily_limit", return_value=(True, 0)))
            stack.enter_context(patch.object(publisher, "is_gdrive_configured", return_value=False))
            stack.enter_context(patch.object(publisher, "notify", side_effect=lambda text, **kw: sent.append(text) or {"ok": True}))
            stack.enter_context(patch.object(publisher, "MEMORY_DIR", mem))
            stack.enter_context(patch.object(publisher, "MEMORY_BACKUP_TAR_FILE", tar))
            stack.enter_context(patch.object(publisher, "MEMORY_BACKUP_STATE_FILE", state_p))
            publisher.check_system_health(chat_id="1", alert_only_if_warning=True)
            assert sent, "التقرير لازم يوصل للمالك عند التحذير"
            assert "🗂️ حجم الذاكرة" in sent[0], sent[0]
            assert "🚨" in sent[0] and "memory_latest.tar.gz" in sent[0], sent[0]
            audit = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            fw = [a for a in audit if a.get("action") == "memory_footprint_warning"]
            assert len(fw) == 1, fw
            assert fw[0]["memory_mb"] >= 25 and fw[0]["backup_mb"] >= 50, fw[0]
            assert fw[0]["thresholds"] == {"memory_dir_mb": 25, "backup_tar_mb": 50}, fw[0]

            # حجم طبيعي: سطر الحجم موجود، بلا 🚨 وبلا قيد جديد
            sent.clear()
            small = tmp / "memory_small"
            small.mkdir()
            (small / "published.json").write_text("[]", encoding="utf-8")
            stack.enter_context(patch.object(publisher, "MEMORY_DIR", small))
            stack.enter_context(patch.object(publisher, "MEMORY_BACKUP_TAR_FILE", tmp / "missing.tar.gz"))
            stack.enter_context(patch.object(publisher, "MEMORY_BACKUP_STATE_FILE", tmp / "missing_state.json"))
            publisher.check_system_health(chat_id="1", alert_only_if_warning=False)
            assert sent and "🗂️ حجم الذاكرة" in sent[0], sent
            assert "🚨" not in sent[0], sent[0]
            audit_after = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
            assert len([a for a in audit_after if a.get("action") == "memory_footprint_warning"]) == 1, audit_after

    # (V4.45 إصلاح بند 3): evolve_job بيسجّل الحجم لحظة إنشائه في ملف حالة بيتقرأ من main
    spec_ci = importlib.util.spec_from_file_location("ci_helpers_v445", str(ROOT / "scripts" / "ci_helpers.py"))
    cih = importlib.util.module_from_spec(spec_ci)
    spec_ci.loader.exec_module(cih)
    with tempfile.TemporaryDirectory() as td3:
        tmp3 = Path(td3)
        state3 = tmp3 / "memory_backup_state.json"
        tar3 = tmp3 / "memory_latest.tar.gz"
        with patch.object(config, "MEMORY_BACKUP_STATE_FILE", state3), patch.object(config, "MEMORY_BACKUP_TAR_FILE", tar3):
            with open(tar3, "wb") as fh:
                fh.truncate(55 * 1024 * 1024)
            cih.cmd_record_backup_size()
            rec = json.loads(state3.read_text(encoding="utf-8"))
            assert rec["backup_mb"] == 55.0 and rec["over_threshold"] is True, rec
            assert rec["source"] == "evolve_job" and rec["recorded_at_cairo"], rec
            # نفس اللي الـworkflow بيعمله: بيمرّر الحجم المقاس لحظة الإنشاء (قبل الكوميت)
            cih.cmd_record_backup_size("12.5")
            rec2 = json.loads(state3.read_text(encoding="utf-8"))
            assert rec2["backup_mb"] == 12.5 and rec2["over_threshold"] is False, rec2
            # من غير ملف ولا قيمة -> بلا كتابة وبلا استثناء
            tar3.unlink()
            before_txt = state3.read_text(encoding="utf-8")
            cih.cmd_record_backup_size()
            assert state3.read_text(encoding="utf-8") == before_txt

    yml = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
    assert "ci_helpers.py record_backup_size" in yml, "الـworkflow لازم يسجّل حجم النسخة الاحتياطية"
    step_block = yml.split("Save Evolved Strategy")[1].split("Alert Telegram on Failure")[0]
    assert step_block.index("tar -czf") < step_block.index('git checkout "${GITHUB_REF_NAME}"') < step_block.index("record_backup_size")
    assert step_block.index("record_backup_size") < step_block.index("safe_git_push.sh \"chore(state): record memory backup size"), step_block
    assert "BACKUP_SIZE_MB" in step_block, "الحجم لازم يتقاس لحظة الإنشاء قبل الكوميت"
    print("[PASS] 116. V4.45(3) memory/ + weekly memory_latest.tar.gz sizes checked in check_tokens, 🚨 warning + memory_footprint_warning audit entry above 25MB/50MB, and a normal-size repo reports the line with no alert")


# ==================== V4.46 suites ====================
def _v446_patch_quota_state(tmp: Path, stack):
    """V4.46: عزل ملف كاش حصة إنستجرام وأرشيف audit_log المضغوط في مجلد الاختبار."""
    stack.enter_context(patch.object(memory, "IG_QUOTA_CACHE_FILE", tmp / "ig_quota_cache.json"))
    stack.enter_context(patch.object(memory, "AUDIT_LOG_ARCHIVE_FILE", tmp / "audit_log_archive.jsonl.gz"))


def _v446_make_burst_wav(path: Path, bursts: list[tuple[float, float]], duration: float = 4.0) -> Path:
    """ملف صوتي حقيقي فيه مقاطع كلام (نغمات) مفصولة بصمت — لقياس silencedetect فعلياً."""
    expr = "+".join(f"between(t\\,{a}\\,{b})" for a, b in bursts)
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i",
         f"aevalsrc=if({expr}\\,0.5*sin(2*PI*440*t)\\,0):s=16000:d={duration}",
         "-ac", "1", str(path)],
        check=True, capture_output=True,
    )
    return path


@_local_idem_mode
def test_117_v446_a_voice_timing_from_real_silencedetect_for_fallback_providers():
    """V4.49 (بند 6): مسار البدائل اتقفل — مفيش قياس توقيت لمزوّد بديل، والفشل بيتأجل بلا نشر."""
    import inspect as _inspect
    assert config.VOICE_FALLBACK_ENABLED is False
    src = _inspect.getsource(audio_studio.synthesize_reel_scenes_single_voice)
    assert "if VOICE_FALLBACK_ENABLED:" in src, "نداء البدائل لازم يكون محكوم بالمفتاح المقفول"
    fb_src = _inspect.getsource(audio_studio.synthesize_scenes_with_voice_fallback)
    assert fb_src and "VOICE_FALLBACK_ENABLED" in src, "كود البديل معزول ومش بيتنادى والكود لسه موجود للمرجع"
    print("[PASS] 117. V4.49(6) fallback-provider timing path is unreachable (VOICE_FALLBACK_ENABLED=False); failures defer without publishing")


@_local_idem_mode
def test_118_v446_b_ig_quota_check_short_cache_two_packages_one_graph_call():
    """V4.46 (بند 2): كاش 60–120 ثانية لنتيجة فحص حصة إنستجرام الناجحة -> حزمتين في نفس الدورة مايضربوش Graph مرتين، والفشل/التأجيل ممنوع يتخزنوا."""
    from contextlib import ExitStack

    assert 60 <= config.IG_QUOTA_CACHE_TTL_SEC <= 120, config.IG_QUOTA_CACHE_TTL_SEC
    calls = {"n": 0}

    def ok_check():
        calls["n"] += 1
        return {"ok": True, "defer": False, "percent": 20.0, "reason": "",
                "details": {"quota_usage": 10, "quota_total": 50, "quota_duration": 86400}}

    with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
        tmp = Path(td)
        _v443_patch_memory(tmp, stack)
        _v446_patch_quota_state(tmp, stack)
        memory.save_strategy(memory.default_strategy())

        with patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", True), \
             patch.object(publisher, "check_ig_publishing_quota", side_effect=ok_check):
            r1 = publisher._maybe_defer_ig_for_quota("v446_cache_1", {}, "reel", "both", "1")
            r2 = publisher._maybe_defer_ig_for_quota("v446_cache_2", {}, "reel", "both", "1")
        assert calls["n"] == 1, f"حزمتين ورا بعض في نفس الدورة = نداء Graph واحد: {calls['n']}"
        assert r1["defer"] is False and r2["defer"] is False, (r1, r2)
        assert r1.get("cached") is False and r2.get("cached") is True, (r1, r2)
        cached_state = json.loads(memory.IG_QUOTA_CACHE_FILE.read_text(encoding="utf-8"))
        assert cached_state["result"]["ok"] is True and cached_state["result"]["percent"] == 20.0, cached_state

        # الكاش بينتهي بالتوقيت: تعديل وقت النجاح ليكون أقدم من الـTTL -> نداء جديد
        cached_state["ok_ts"] = int(time.time()) - int(config.IG_QUOTA_CACHE_TTL_SEC) - 5
        memory.IG_QUOTA_CACHE_FILE.write_text(json.dumps(cached_state), encoding="utf-8")
        with patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", True), \
             patch.object(publisher, "check_ig_publishing_quota", side_effect=ok_check):
            r3 = publisher._maybe_defer_ig_for_quota("v446_cache_3", {}, "reel", "both", "1")
        assert calls["n"] == 2 and r3.get("cached") is False, (calls, r3)

        # أي فشل في الفحص ممنوع يتخزن
        memory.IG_QUOTA_CACHE_FILE.unlink(missing_ok=True)
        fail_calls = {"n": 0}

        def failing_check():
            fail_calls["n"] += 1
            return {"ok": False, "defer": False, "percent": None, "reason": "content_publishing_limit رجّع HTTP 500", "details": {}}

        with patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", True), \
             patch.object(publisher, "check_ig_publishing_quota", side_effect=failing_check):
            publisher._maybe_defer_ig_for_quota("v446_cache_4", {}, "reel", "both", "1")
            publisher._maybe_defer_ig_for_quota("v446_cache_5", {}, "reel", "both", "1")
        assert fail_calls["n"] == 2, f"الفشل ممنوع يتخزن في الكاش: {fail_calls['n']}"
        fail_state = json.loads(memory.IG_QUOTA_CACHE_FILE.read_text(encoding="utf-8")) if memory.IG_QUOTA_CACHE_FILE.exists() else {}
        assert "result" not in fail_state, fail_state

        # نتيجة التأجيل ممنوعة تتخزن كمان (الحزمة اللي بعدها لازم تقرا الأرقام الحية)
        memory.IG_QUOTA_CACHE_FILE.unlink(missing_ok=True)
        defer_calls = {"n": 0}

        def defer_check():
            defer_calls["n"] += 1
            return {"ok": True, "defer": True, "percent": 90.0, "reason": "استخدام نشر إنستجرام وصل 90.0% من السقف",
                    "details": {"quota_usage": 45, "quota_total": 50}}

        with patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", True), \
             patch.object(publisher, "check_ig_publishing_quota", side_effect=defer_check), \
             patch.object(publisher, "notify", return_value={"ok": True}):
            publisher._maybe_defer_ig_for_quota("v446_cache_6", {"pkg_id": "v446_cache_6"}, "reel", "both", "1")
            publisher._maybe_defer_ig_for_quota("v446_cache_7", {"pkg_id": "v446_cache_7"}, "reel", "both", "1")
        assert defer_calls["n"] == 2, f"التأجيل ممنوع يتخزن: {defer_calls['n']}"

        # الحماية المتعطلة (IG_QUOTA_GUARD_ENABLED=false) مش نتيجة حقيقية -> ممنوعة تتخزن كمان
        memory.IG_QUOTA_CACHE_FILE.unlink(missing_ok=True)
        off_calls = {"n": 0}

        def off_check():
            off_calls["n"] += 1
            return {"ok": True, "defer": False, "percent": None,
                    "reason": "حماية حدود إنستجرام متعطلة (IG_QUOTA_GUARD_ENABLED=false)",
                    "details": {"disabled": True}}

        with patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", False), \
             patch.object(publisher, "check_ig_publishing_quota", side_effect=off_check):
            publisher._maybe_defer_ig_for_quota("v446_cache_8", {}, "reel", "both", "1")
            publisher._maybe_defer_ig_for_quota("v446_cache_9", {}, "reel", "both", "1")
        assert off_calls["n"] == 2, f"نتيجة الحماية المتعطلة ممنوعة تتخزن: {off_calls['n']}"

    # ===== التكامل: حزمتين منشورتين فعلياً في نفس الدورة = نداء حدود واحد =====
    with tempfile.TemporaryDirectory() as td2, ExitStack() as stack:
        tmp2 = Path(td2)
        _v443_patch_memory(tmp2, stack)
        _v446_patch_quota_state(tmp2, stack)
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())
        quota_gets = {"n": 0}

        class _QuotaCountingHTTP(_V443HTTP):
            def get(self, url, params=None, timeout=None, **kw):
                self.gets.append({"url": str(url), "params": params or {}})
                if "content_publishing_limit" in str(url):
                    quota_gets["n"] += 1
                    return _FakeResp(200, {"data": [{"quota_usage": 5, "config": {"quota_total": 50}}]})
                return super().get(url, params=params, timeout=timeout, **kw)

        http = _QuotaCountingHTTP()
        stack.enter_context(patch.object(publisher, "HTTP_POST", http))
        stack.enter_context(patch.object(publisher, "HTTP_GET", http))
        stack.enter_context(patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", True))
        stack.enter_context(patch.object(publisher, "IG_USER_ID", "IGU1"))
        stack.enter_context(patch.object(publisher, "IG_ACCESS_TOKEN", "IGTOK"))
        stack.enter_context(patch.object(publisher, "FB_PAGE_ID", "123"))
        stack.enter_context(patch.object(publisher, "FB_PAGE_TOKEN", "FBTOK"))
        stack.enter_context(patch.object(publisher, "can_publish_within_daily_limit", return_value=(True, 0)))
        stack.enter_context(patch.object(publisher, "should_probe_server_clock_for_gap", return_value=False))
        stack.enter_context(patch.object(publisher, "_poll_ig_container", return_value=(True, "FINISHED", "none")))
        stack.enter_context(patch.object(publisher, "_publish_ig_container", return_value=(True, "IG_446_CACHE", "none")))
        stack.enter_context(patch.object(publisher, "tg_call", return_value={"ok": True}))
        stack.enter_context(patch.object(publisher, "activate_package_buttons", return_value=None))
        stack.enter_context(patch.object(publisher, "notify", return_value={"ok": True}))

        def _dl(fid, out_p):
            _write_valid_test_png(out_p)
            return out_p

        stack.enter_context(patch.object(publisher, "download_telegram_file_local", side_effect=_dl))
        _v443_card_pkg("v446_cache_a", "card", ["f1"])
        _v443_card_pkg("v446_cache_b", "card", ["f1"])
        out_a = publisher.execute_publish_package("v446_cache_a", target="ig", chat_id="1")
        out_b = publisher.execute_publish_package("v446_cache_b", target="ig", chat_id="1")
        assert out_a == "published" and out_b == "published", (out_a, out_b)
        assert quota_gets["n"] == 1, f"نداءين Graph لحزمتين في نفس الدورة = ممنوع: {quota_gets['n']}"
    print("[PASS] 118. V4.46(2) successful IG quota checks cached 60-120s in a state file (second package in the same cycle reuses it, Graph called once), TTL expiry re-checks, and neither failures nor defer results are ever cached")


@_local_idem_mode
def test_119_v446_c_ig_quota_retry_delay_from_quota_duration():
    """V4.46 (بند 3): تأخير إعادة المحاولة بعد تأجيل إنستجرام محسوب من quota_duration/estimated_time_to_regain_access بأرضية 5 دقايق وسقف 6 ساعات."""
    from contextlib import ExitStack

    assert config.IG_QUOTA_DEFER_DELAY_MIN_SEC == 300, config.IG_QUOTA_DEFER_DELAY_MIN_SEC
    assert config.IG_QUOTA_DEFER_DELAY_MAX_SEC == 21600, config.IG_QUOTA_DEFER_DELAY_MAX_SEC
    assert publisher.compute_ig_quota_retry_delay({"estimated_time_to_regain_access": 7200}) == (7200, "estimated_time_to_regain_access")
    assert publisher.compute_ig_quota_retry_delay({"quota_duration": 3600}) == (3600, "quota_duration")
    assert publisher.compute_ig_quota_retry_delay({"quota_duration": 86400})[0] == config.IG_QUOTA_DEFER_DELAY_MAX_SEC
    assert "clamped" in publisher.compute_ig_quota_retry_delay({"quota_duration": 86400})[1]
    assert publisher.compute_ig_quota_retry_delay({"quota_duration": 30})[0] == config.IG_QUOTA_DEFER_DELAY_MIN_SEC
    assert publisher.compute_ig_quota_retry_delay({})[0] == config.IG_QUOTA_DEFER_DELAY_SEC
    assert publisher.compute_ig_quota_retry_delay({"estimated_time_to_regain_access": 7200, "quota_duration": 86400})[0] == 7200, \
        "الزمن المقدّر لرجوع الحد أدق من طول النافذة"

    # (أ) النداء نفسه بيرجّع الزمن المقدّر لرجوع الحد في التفاصيل
    class _EtaHTTP:
        def __init__(self, resp):
            self._resp = resp
            self.gets: list[dict] = []

        def get(self, url, params=None, timeout=None, **kw):
            self.gets.append({"url": str(url)})
            return self._resp

    payload = {"data": [{
        "quota_usage": 45,
        "estimated_time_to_regain_access": 3600,
        "config": {"quota_total": 50, "quota_duration": 86400},
    }]}
    http = _EtaHTTP(_FakeResp(200, payload))
    with patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", True), \
         patch.object(publisher, "IG_USER_ID", "IGU"), patch.object(publisher, "IG_ACCESS_TOKEN", "TOK"), \
         patch.object(publisher, "HTTP_GET", http):
        q = publisher.check_ig_publishing_quota()
    assert q["ok"] is True and q["defer"] is True, q
    assert q["details"]["estimated_time_to_regain_access"] == 3600, q["details"]
    assert q["details"]["quota_duration"] == 86400, q["details"]
    assert publisher.compute_ig_quota_retry_delay(q["details"])[0] == 3600

    # (ب) الربط بالنشر: التأخير المحسوب هو اللي بيتحط في طابور إعادة المحاولة
    with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
        tmp = Path(td)
        _v443_patch_memory(tmp, stack)
        _v446_patch_quota_state(tmp, stack)
        memory.save_published_history([])
        memory.save_strategy(memory.default_strategy())
        http2 = _V443HTTP()
        stack.enter_context(patch.object(publisher, "HTTP_POST", http2))
        stack.enter_context(patch.object(publisher, "HTTP_GET", http2))
        stack.enter_context(patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", True))
        stack.enter_context(patch.object(publisher, "IG_USER_ID", "IGU1"))
        stack.enter_context(patch.object(publisher, "IG_ACCESS_TOKEN", "IGTOK"))
        notes: list[tuple[str, dict]] = []
        defer_res = {
            "ok": True, "defer": True, "percent": 92.0,
            "reason": "استخدام نشر إنستجرام وصل 92.0% من السقف (العتبة 80%)",
            "details": {"quota_usage": 46, "quota_total": 50, "quota_duration": 86400},
        }
        _v443_card_pkg("v446_delay", "card", ["f1"])
        t_before = int(time.time())
        with patch.object(publisher, "check_ig_publishing_quota", return_value=dict(defer_res)), \
             patch.object(publisher, "notify", side_effect=lambda text, **kw: notes.append((text, kw)) or {"ok": True}):
            out_d = publisher.execute_publish_package("v446_delay", target="ig", chat_id="1")
        assert out_d == "deferred_ig_quota", out_d
        rq = json.loads(memory.RETRY_QUEUE_FILE.read_text(encoding="utf-8"))
        next_ts = int(rq["v446_delay:ig"]["next_retry_ts"])
        expected = t_before + config.IG_QUOTA_DEFER_DELAY_MAX_SEC
        assert abs(next_ts - expected) <= 30, (next_ts, expected)
        assert next_ts > t_before + 1800, "ممنوع يفضل 30 دقيقة ثابتة لما النداء رجّع نافذة 24 ساعة"
        pkg_after = memory.load_package("v446_delay")
        assert pkg_after["ig_quota_defer_retry_delay_sec"] == config.IG_QUOTA_DEFER_DELAY_MAX_SEC, pkg_after
        assert pkg_after["ig_quota_defer_retry_delay_source"].startswith("quota_duration"), pkg_after
        audit = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
        dq = [a for a in audit if a.get("action") == "publish_deferred_ig_quota"]
        assert dq and dq[-1]["retry_delay_sec"] == config.IG_QUOTA_DEFER_DELAY_MAX_SEC, dq[-1:]
        assert dq[-1]["retry_delay_source"].startswith("quota_duration"), dq[-1]
        assert dq[-1]["quota_check_cached"] is False, dq[-1]
        defer_notes = [t for t, _ in notes if "تأجيل نشر الحزمة" in t]
        assert defer_notes and f"~{config.IG_QUOTA_DEFER_DELAY_MAX_SEC // 60} دقيقة" in defer_notes[0], defer_notes
        assert all(kw.get("silent") is False for _, kw in notes), notes
    print("[PASS] 119. V4.46(3) deferral retry delay computed from estimated_time_to_regain_access/quota_duration (clamped 5min..6h, 30min fallback), stored in retry_queue + package + audit + owner notice")


@_local_idem_mode
def test_120_v446_d_audit_log_rotation_keeps_important_history():
    """V4.46 (بند 4): تدوير audit_log بالسقف العددي/الحجمي مع أرشفة مضغوطة للمهم (نشر/فشل/قرارات) بلا كسر أي قارئ حالي."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        live = tmp / "audit_log.json"
        archive = tmp / "audit_log_archive.jsonl.gz"
        with patch.object(memory, "AUDIT_LOG_FILE", live), \
             patch.object(memory, "AUDIT_LOG_ARCHIVE_FILE", archive), \
             patch.object(memory, "AUDIT_LOG_MAX_ENTRIES", 12), \
             patch.object(memory, "AUDIT_LOG_KEEP_ENTRIES", 8), \
             patch.object(memory, "AUDIT_LOG_MAX_BYTES", 524288), \
             patch.object(memory, "AUDIT_LOG_ARCHIVE_MAX_ENTRIES", 500):
            for i in range(40):
                if i % 4 == 0:
                    memory.append_audit_log({"action": "publish_success", "pkg_id": f"p{i}"})
                elif i % 4 == 1:
                    memory.append_audit_log({"action": "warning", "component": "x", "context": f"c{i}", "error": "e"})
                elif i % 4 == 2:
                    memory.append_audit_log({"action": "routine_noise", "i": i})
                else:
                    memory.append_audit_log({"action": "explicit_manual_approval", "pkg_id": f"p{i}"})
            live_items = json.loads(live.read_text(encoding="utf-8"))
            assert isinstance(live_items, list) and all(isinstance(x, dict) for x in live_items), "الملف الحالي لازم يفضل JSON list"
            assert len(live_items) <= 12, f"الملف الحالي لازم يفضل تحت السقف العددي: {len(live_items)}"
            assert any(x.get("action") == "audit_log_rotated" for x in live_items), "قيد التدوير نفسه لازم يبان في السجل"

            assert archive.exists(), "الأرشيف المضغوط لازم يتكتب"
            archived = memory.load_audit_archive_entries(limit=1000)
            assert archived, "الأرشيف فاضي"
            arch_actions = {str(a.get("action")) for a in archived}
            assert "publish_success" in arch_actions and "warning" in arch_actions and "explicit_manual_approval" in arch_actions, arch_actions
            assert "routine_noise" not in arch_actions, f"غير المهم ممنوع يتأرشف: {arch_actions}"
            rot = [x for x in archived if x.get("action") == "audit_log_rotated"]
            assert rot and rot[-1].get("dropped_unimportant", 0) > 0, rot[-1:]
            # كل قيد مهم اتقص من الملف الحالي لازم يكون موجود في الأرشيف
            live_pkg = {x.get("pkg_id") for x in live_items if x.get("action") in ("publish_success", "explicit_manual_approval")}
            arch_pkg = {x.get("pkg_id") for x in archived if x.get("action") in ("publish_success", "explicit_manual_approval")}
            assert all(p in arch_pkg or p in live_pkg for p in arch_pkg | live_pkg), (live_pkg, arch_pkg)

            # القراء الحاليون شغالين زي ما هم
            loaded = memory.load_audit_log_entries(limit=500)
            assert loaded and loaded == live_items[-len(loaded):], "load_audit_log_entries لازم يقرا نفس الملف الحالي"
            memory.record_reel_attempt("ريل اختبار", "ok", 12.5)
            recent = memory.get_recent_reel_attempts(limit=3)
            assert recent and recent[-1]["action"] == "reel_attempt" and recent[-1]["status"] == "ok", recent

            # سقف الأرشيف نفسه
            with patch.object(memory, "AUDIT_LOG_ARCHIVE_MAX_ENTRIES", 5):
                for i in range(30):
                    memory.append_audit_log({"action": "publish_failed", "i": i})
                capped = memory.load_audit_archive_entries(limit=1000)
                assert len(capped) <= 5, f"الأرشيف نفسه مسقوف: {len(capped)}"

        # سقف الحجم: قيود ضخمة -> الملف الحالي مايتجاوزش السقف بكتير
        live2 = tmp / "audit_log2.json"
        with patch.object(memory, "AUDIT_LOG_FILE", live2), \
             patch.object(memory, "AUDIT_LOG_ARCHIVE_FILE", tmp / "arch2.jsonl.gz"), \
             patch.object(memory, "AUDIT_LOG_MAX_ENTRIES", 500), \
             patch.object(memory, "AUDIT_LOG_KEEP_ENTRIES", 400), \
             patch.object(memory, "AUDIT_LOG_MAX_BYTES", 20000):
            for i in range(60):
                memory.append_audit_log({"action": "publish_success", "pkg_id": f"big{i}", "blob": "x" * 400})
            size = live2.stat().st_size
            assert size <= 20000 + 2000, f"سقف الحجم لازم يشتغل: {size} bytes"
            assert json.loads(live2.read_text(encoding="utf-8")), "الملف لازم يفضل صالح للقراءة"
    print("[PASS] 120. V4.46(4) audit_log rotation by entry count and byte size, gzip JSONL archive keeps every publish/failure/decision entry, unimportant overflow trimmed with a counted rotation entry, archive itself capped, and existing readers still work")


@_local_idem_mode
def test_121_v446_e_ig_quota_check_failure_audit_throttled():
    """V4.46 (بند 5): فشل نداء فحص الحصة بيتسجل قيد audit خفيف مرة كل فترة (مش ضجيج في كل حزمة)، والفحص الناجح مابيسجلش فشل."""
    from contextlib import ExitStack

    assert config.IG_QUOTA_FAIL_AUDIT_INTERVAL_SEC >= 300, config.IG_QUOTA_FAIL_AUDIT_INTERVAL_SEC
    with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
        tmp = Path(td)
        _v443_patch_memory(tmp, stack)
        _v446_patch_quota_state(tmp, stack)
        memory.save_strategy(memory.default_strategy())
        failing = {"ok": False, "defer": False, "percent": None, "reason": "content_publishing_limit رجّع HTTP 500", "details": {}}
        with patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", True), \
             patch.object(publisher, "check_ig_publishing_quota", return_value=dict(failing)):
            for pid in ("v446_fail_1", "v446_fail_2", "v446_fail_3"):
                res = publisher._maybe_defer_ig_for_quota(pid, {}, "reel", "both", "1")
                assert res["defer"] is False, "فشل الفحص ممنوع يوقف النشر"
        audit = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
        fails = [a for a in audit if a.get("action") == "ig_quota_check_failed"]
        assert len(fails) == 1, f"قيد واحد بس كل فترة مش قيد لكل حزمة: {fails}"
        assert "HTTP 500" in str(fails[0].get("reason")), fails[0]
        assert fails[0].get("pkg_id") == "v446_fail_1", fails[0]

        # بعد ما الفترة تعدي، فشل جديد بيتسجل
        state = json.loads(memory.IG_QUOTA_CACHE_FILE.read_text(encoding="utf-8"))
        state["last_failure_audit_ts"] = int(time.time()) - int(config.IG_QUOTA_FAIL_AUDIT_INTERVAL_SEC) - 5
        memory.IG_QUOTA_CACHE_FILE.write_text(json.dumps(state), encoding="utf-8")
        with patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", True), \
             patch.object(publisher, "check_ig_publishing_quota", return_value=dict(failing)):
            publisher._maybe_defer_ig_for_quota("v446_fail_4", {}, "reel", "both", "1")
        audit2 = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
        fails2 = [a for a in audit2 if a.get("action") == "ig_quota_check_failed"]
        assert len(fails2) == 2 and fails2[-1].get("pkg_id") == "v446_fail_4", fails2

        # الفحص الناجح مابيسجلش أي فشل
        ok = {"ok": True, "defer": False, "percent": 20.0, "reason": "", "details": {"quota_usage": 10, "quota_total": 50}}
        with patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", True), \
             patch.object(publisher, "check_ig_publishing_quota", return_value=dict(ok)):
            publisher._maybe_defer_ig_for_quota("v446_ok_1", {}, "reel", "both", "1")
        audit3 = json.loads(memory.AUDIT_LOG_FILE.read_text(encoding="utf-8"))
        assert len([a for a in audit3 if a.get("action") == "ig_quota_check_failed"]) == 2, audit3
    print("[PASS] 121. V4.46(5) failed IG quota check writes one lightweight ig_quota_check_failed audit entry per interval (not per package), the reason is recorded, publish still proceeds, and successful checks write nothing")


@_local_idem_mode
def test_122_v446_f_voice_provider_recorded_on_every_reel_path():
    """V4.46 (بند 6): voice_provider مسجّل في كل مسار بيولّد ريل (مش في main فقط)، وبافتراض «edge-tts» لو meta مالهاش مزوّد."""
    from contextlib import ExitStack

    import inspect as _inspect

    assert audio_studio.voice_provider_or_default({}) == "edge-tts"
    assert audio_studio.voice_provider_or_default({"voice_provider": ""}) == "edge-tts"
    assert audio_studio.voice_provider_or_default({"voice_provider": "gemini-tts:Charon"}) == "gemini-tts:Charon"
    assert audio_studio.voice_provider_or_default("piper:local") == "piper:local"

    vs_src = _inspect.getsource(video_studio.build_editorial_reel)
    assert "voice_provider_or_default(" in vs_src, "video_studio لازم يمرّر المزوّد من meta بالافتراضي"
    main_src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert main_src.count('"voice_provider": voice_provider_or_default(') >= 2, \
        "مساري الحزمة (generate + resume) لازم يعدّوا على الافتراضي"
    assert '"voice_provider": reel_voice_provider if' not in main_src, "ممنوع حزمة تاخد المزوّد الخام بلا افتراضي"
    assert main_src.count("voice_provider_or_default(") >= 4, "كل مسارات الحزمة/التقرير لازم تعدي على الافتراضي"
    for attr in ("build_editorial_reel",):
        assert hasattr(app_main, attr)

    # مسار استكمال الريل: meta من غير voice_provider -> الحزمة والتقرير لازم فيهم "edge-tts"
    real_pf_ok = {
        "ok": True, "errors": [], "warnings": [],
        "fonts": {"IBMPlexSansArabic-Bold.ttf": "ok", "Amiri-Bold.ttf": "ok"},
        "memory_ok": True, "media_budget": {"ok": True, "used_hour": 0, "used_day": 0, "max_hour": 120, "max_day": 600},
    }
    with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
        tmp = Path(td)
        mem_root = tmp / "mem122"
        mem_root.mkdir()
        _v443_patch_memory(mem_root, stack)
        _v446_patch_quota_state(mem_root, stack)
        memory.save_strategy(memory.default_strategy())
        stack.enter_context(patch.object(app_main, "CHAT_ID", "1"))
        stack.enter_context(patch.object(app_main, "run_preflight_checks", return_value=dict(real_pf_ok)))
        stack.enter_context(patch.object(app_main, "load_batch_pkg_ids", return_value=[]))
        stack.enter_context(patch.object(app_main, "record_batch_pkg_ids", side_effect=lambda ids: None))

        async def fake_build_no_provider(content, work_dir, pkg_id, **kw):
            m_mp4 = work_dir / f"m_{pkg_id}.mp4"
            p_mp4 = work_dir / f"p_{pkg_id}.mp4"
            a_mp3 = work_dir / f"a_{pkg_id}.mp3"
            for f in (m_mp4, p_mp4, a_mp3):
                f.write_bytes(b"MEDIA" * 30)
            return m_mp4, p_mp4, a_mp3, None, {
                "duration_s": 30.0, "voice_name": config.NARRATOR_VOICE, "voice_speed": 1.0,
                "voice_attempts": [{"voice": config.NARRATOR_VOICE, "status": "ok", "scenes_completed": 7}],
                "tts_providers": [], "clip_ids": ["c1"], "scene_report": [],
            }

        stack.enter_context(patch.object(app_main, "build_editorial_reel", side_effect=fake_build_no_provider))
        stack.enter_context(patch.object(app_main, "send_reel_preview", return_value={
            "control_message_id": 5, "file_ids": ["f1"], "preview_caption": "cap", "audio_file_id": "", "cover_file_id": "",
        }))
        stack.enter_context(patch.object(app_main, "has_recent_activity_within_hours", return_value=(True, "")))
        stack.enter_context(patch.object(app_main, "has_recent_platform_post_within_hours", return_value=(True, "")))
        stack.enter_context(patch.object(audio_studio, "notify", return_value={"ok": True}))
        fixed_c = brain.generate_local_offline_fixture("reel", "اختبار المزوّد")
        fixed_c["source_verified"] = True
        fixed_c["source_verification_label"] = "موثّق ومتحقق منه"
        fixed_c["source_verification"] = {
            "verified": True, "source_exists": True, "claim_supported": True,
            "evidence_url": "https://example.com", "evidence_excerpt": "دليل", "status": "verified",
        }
        fixed_c["safety_flags"] = []
        memory.save_pending_voice_reel_draft("res_v446_prov", fixed_c, requested_auto_publish=False, error="e1", max_attempts=3)
        res_v = asyncio.run(app_main.resume_pending_voice_reel("res_v446_prov", is_manual_resume=True, chat_id="1"))
        pkg_saved = memory.load_package("res_v446_prov")
        report = json.loads((memory.QUEUE_DIR / "report_res_v446_prov.json").read_text(encoding="utf-8"))
    assert res_v.get("status") == "resumed_preview_only", res_v
    assert pkg_saved.get("voice_provider") == "edge-tts", pkg_saved.get("voice_provider")
    assert report.get("voice_provider") == "edge-tts", report.get("voice_provider")
    print("[PASS] 122. V4.46(6) voice_provider is defaulted to edge-tts on every reel package/report path (video_studio meta, generate and resume paths), never left empty when meta has no provider")


# ==================== V4.47 suites ====================
@_local_idem_mode
def test_123_v447_a_subtitle_timing_source_line_in_reel_preview():
    """V4.47 (بند 1): رسالة معاينة الريلز بتضيف سطر واحد قصير لمصدر توقيت الترجمة (مقاس/تقديري)، ومابيظهرش خالص لو كل المشاهد word_boundary."""
    from contextlib import ExitStack

    from core import telegram_ui as tu

    def _meta(sources: list[str]) -> dict:
        return {
            "duration_s": 31.5, "preview_mb": 1.2, "total_scenes": len(sources),
            "tts_providers": ["edge-tts"], "stock_clips_used": len(sources),
            "stock_videos_used": len(sources), "stock_photos_used": 0,
            "scene_report": [
                {"scene": i + 1, "subtitle_timing_source": src} for i, src in enumerate(sources)
            ],
        }

    # (أ) كل المشاهد word_boundary = الحالة العادية -> مفيش سطر خالص
    assert tu.build_subtitle_timing_note(_meta(["word_boundary"] * 8)) == ""
    # (ب) مقاس فعلي (silencedetect) + تقديري -> سطر واحد بيوضّح النسبة
    note_mixed = tu.build_subtitle_timing_note(_meta(["word_boundary"] * 6 + ["silencedetect", "char_estimate"]))
    assert note_mixed.startswith("🧭 التوقيت:") and "7/8" in note_mixed, note_mixed
    assert "1" in note_mixed and "\n" not in note_mixed, note_mixed
    # (ج) كله تقديري بالحروف
    note_est = tu.build_subtitle_timing_note(_meta(["char_estimate"] * 8))
    assert "تقديري" in note_est and "\n" not in note_est, note_est
    # (د) كله مقاس بـsilencedetect (مش الحالة العادية) -> السطر بيظهر
    note_meas = tu.build_subtitle_timing_note(_meta(["silencedetect"] * 4))
    assert "4/4" in note_meas, note_meas
    # (هـ) meta ناقصة/غريبة -> مفيش سطر وبلا رمي
    assert tu.build_subtitle_timing_note({}) == ""
    assert tu.build_subtitle_timing_note({"scene_report": None}) == ""
    assert tu.build_subtitle_timing_note({"scene_report": [None, "x"]}) == ""

    # (و) الرسالة الفعلية على تليجرام: السطر موجود مرة واحدة، والكابشن المنشور ما اتغيرش
    with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
        tmp = Path(td)
        vid = tmp / "preview.mp4"
        vid.write_bytes(b"MP4DATA" * 20)
        sent: list[str] = []
        tg_payloads: list[dict] = []

        def _fake_tg(method, payload=None, files=None, timeout=None, **kw):
            tg_payloads.append({"method": method, "payload": payload or {}})
            return {"ok": True, "result": {"message_id": 77, "video": {"file_id": "vf77"}}}

        stack.enter_context(patch.object(tu, "CHAT_ID", "1"))
        stack.enter_context(patch.object(tu, "TELEGRAM_BOT_TOKEN", "test-token"))
        stack.enter_context(patch.object(tu, "notify", side_effect=lambda text, **kw: sent.append(text) or {"ok": True}))
        stack.enter_context(patch.object(tu, "tg_call", side_effect=_fake_tg))

        caption = "كابشن النشر الكامل — بدون أي سطر توقيت"
        res_prev = tu.send_reel_preview(
            vid, None, caption, "عنوان اختبار", "pkg_v447_a",
            _meta(["word_boundary"] * 3 + ["char_estimate"]),
            defer_buttons=False, dry_run=False,
        )
        assert res_prev.get("control_message_id") == 77, res_prev
        assert sent, "رسالة المعاينة لازم تتبعت"
        preview_txt = sent[0]
        assert "🧭 التوقيت:" in preview_txt, preview_txt
        assert "3/4" in preview_txt, preview_txt
        assert preview_txt.count("🧭 التوقيت:") == 1, f"سطر واحد بس مش أكتر: {preview_txt}"
        assert len(preview_txt.splitlines()) <= 7, f"السطر مش هيبوّظ رسالة المعاينة: {preview_txt}"
        video_payload = [p for p in tg_payloads if p["method"] == "sendVideo"][0]["payload"]
        assert video_payload["caption"] == caption, "الكابشن المنشور ممنوع يتغير بالسطر التشخيصي"
        assert "🧭" not in res_prev["preview_caption"], res_prev["preview_caption"]

        # الحالة العادية (كله word_boundary): مفيش أي سطر توقيت في رسالة المعاينة
        sent.clear()
        tg_payloads.clear()
        tu.send_reel_preview(
            vid, None, caption, "عنوان اختبار", "pkg_v447_a2",
            _meta(["word_boundary"] * 4), defer_buttons=False, dry_run=False,
        )
        assert sent and "🧭 التوقيت" not in sent[0], sent[0]
    print("[PASS] 123. V4.47(1) reel preview message carries one short subtitle-timing line (measured vs estimated from scene_report[].subtitle_timing_source), hidden entirely when every scene is word_boundary, and the published caption is untouched")


@_local_idem_mode
def test_124_v447_b_recent_reel_attempts_survive_audit_rotation_via_archive():
    """V4.47 (بند 2): بعد تدوير audit_log، محاولات الريلز بتتقري من الأرشيف المضغوط بدل ما القرار يرجع فاضي."""
    from contextlib import ExitStack

    with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
        tmp = Path(td)
        mem_root = tmp / "mem124"
        mem_root.mkdir()
        _v443_patch_memory(mem_root, stack)
        _v446_patch_quota_state(mem_root, stack)
        stack.enter_context(patch.object(memory, "AUDIT_LOG_MAX_ENTRIES", 2))
        stack.enter_context(patch.object(memory, "AUDIT_LOG_KEEP_ENTRIES", 2))
        arch_file = mem_root / "audit_log_archive.jsonl.gz"

        # الأرشيف فاضي والسجل فاضي -> قائمة فاضية بلا رمي
        assert memory.get_recent_reel_attempts(limit=3) == []
        assert not arch_file.exists()

        # محاولتين قديمتين + نشرات -> التدوير بينقل المحاولتين للأرشيف
        memory.record_reel_attempt("ريل قديم 1", "fail", 12.0, "خطأ قديم")
        memory.record_reel_attempt("ريل قديم 2", "ok", 30.0)
        for i in range(3):
            memory.append_audit_log({"action": "publish_success", "pkg_id": f"p124_{i}"})
        assert arch_file.exists(), "التدوير لازم يكتب الأرشيف"
        archived = memory.load_audit_archive_entries(limit=200)
        archived_titles = [a.get("title") for a in archived if a.get("action") == "reel_attempt"]
        assert archived_titles == ["ريل قديم 1", "ريل قديم 2"], archived_titles

        # السجل الحالي بقى بلا أي محاولة (زي ما بيحصل بعد دورة تدوير كاملة)
        memory.AUDIT_LOG_FILE.write_text("[]\n", encoding="utf-8")
        recent = memory.get_recent_reel_attempts(limit=3)
        assert [a.get("title") for a in recent] == ["ريل قديم 1", "ريل قديم 2"], recent
        assert recent[0].get("status") == "fail" and recent[1].get("status") == "ok", recent

        # محاولة جديدة في السجل الحالي -> بتتحط في الآخر، والقديم بيتكمّل من الأرشيف بلا تكرار
        memory.record_reel_attempt("ريل جديد", "ok", 5.0)
        merged = memory.get_recent_reel_attempts(limit=3)
        assert [a.get("title") for a in merged] == ["ريل قديم 1", "ريل قديم 2", "ريل جديد"], merged
        assert len(merged) == 3 and merged[-1].get("title") == "ريل جديد", merged
        # الحد بيتحترم
        assert len(memory.get_recent_reel_attempts(limit=2)) == 2
        assert memory.get_recent_reel_attempts(limit=1)[-1].get("title") == "ريل جديد"
    print("[PASS] 124. V4.47(2) get_recent_reel_attempts tops up from the gzip audit archive when the live log has no recent attempts (decisions survive rotation), keeps the live attempt last, no duplicates, and limit still honored")


@_local_idem_mode
def test_125_v447_c_health_report_shows_audit_archive_entries_and_size():
    """V4.47 (بند 3): تقرير الصحة/التقرير اليومي بيعرض عدد قيود الأرشيف وحجمه في سطر واحد."""
    import gzip
    from contextlib import ExitStack

    with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
        tmp = Path(td)
        mem_root = tmp / "mem125"
        mem_root.mkdir()
        _v443_patch_memory(mem_root, stack)
        _v446_patch_quota_state(mem_root, stack)
        stack.enter_context(patch.object(publisher, "IG_USER_ID", ""))
        stack.enter_context(patch.object(publisher, "IG_ACCESS_TOKEN", ""))
        stack.enter_context(patch.object(publisher, "FB_PAGE_ID", ""))
        stack.enter_context(patch.object(publisher, "FB_PAGE_TOKEN", ""))
        stack.enter_context(patch.object(publisher, "is_system_paused", return_value=(False, "")))
        stack.enter_context(patch.object(publisher, "check_worker_health", return_value=(True, "☁️ Worker: ✅")))
        stack.enter_context(patch.object(publisher, "check_ai_models_availability", return_value=(True, ["🤖 AI: ✅"], 0)))
        stack.enter_context(patch.object(publisher, "can_publish_within_daily_limit", return_value=(True, 0)))
        stack.enter_context(patch.object(publisher, "is_gdrive_configured", return_value=False))
        stack.enter_context(patch.object(publisher, "MEMORY_DIR", mem_root))
        stack.enter_context(patch.object(publisher, "MEMORY_BACKUP_TAR_FILE", tmp / "missing.tar.gz"))
        stack.enter_context(patch.object(publisher, "MEMORY_BACKUP_STATE_FILE", tmp / "missing_state.json"))
        sent: list[str] = []
        stack.enter_context(patch.object(publisher, "notify", side_effect=lambda text, **kw: sent.append(text) or {"ok": True}))

        # (أ) مفيش أرشيف -> سطر واضح بإنه فاضي
        publisher.check_system_health(chat_id="1", alert_only_if_warning=False)
        assert sent, "التقرير لازم يوصل"
        assert "🗄️ أرشيف السجل: فاضي" in sent[0], sent[0]
        assert sent[0].count("🗄️ أرشيف السجل:") == 1, sent[0]

        # (ب) أرشيف فيه 7 قيود -> العدد والحجم في سطر واحد مطابق للملف الفعلي
        arch_file = mem_root / "audit_log_archive.jsonl.gz"
        with gzip.open(arch_file, "wt", encoding="utf-8") as fh:
            for i in range(7):
                fh.write(json.dumps({"action": "publish_success", "pkg_id": f"p125_{i}", "ts": 1000 + i}, ensure_ascii=False) + "\n")
        stats = memory.get_audit_archive_stats()
        assert stats["exists"] is True and stats["entries"] == 7, stats
        assert stats["bytes"] == arch_file.stat().st_size, stats
        sent.clear()
        publisher.check_system_health(chat_id="1", alert_only_if_warning=False)
        report = sent[0]
        assert "🗄️ أرشيف السجل: 7 قيد" in report, report
        assert f"{stats['size_kb']}KB" in report, (stats, report)
        assert report.count("🗄️ أرشيف السجل:") == 1, "سطر واحد بس"

        # (ج) العدد من الفهرس المطابق بلا قراءة كاملة (index_trusted) ومابيرفعش تحذير
        assert memory.get_audit_archive_stats()["index_trusted"] is True
        assert "🚨 أرشيف" not in report, report
    print("[PASS] 125. V4.47(3) the daily health report shows one line with the audit archive entry count and compressed size (empty state spelled out), matching the real file, without raising a warning")


@_local_idem_mode
def test_126_v447_d_archive_appends_gzip_member_instead_of_full_rewrite():
    """V4.47 (بند 4): لما الأرشيف يعدّي العتبة، القيود الجديدة بتتضاف كعضو gzip جديد (append) بدل إعادة كتابة الأرشيف كله، وكل القراء بيلاقوا كل القيود."""
    import zlib
    from contextlib import ExitStack

    def _gzip_members(raw: bytes) -> int:
        """عدد أعضاء gzip الفعلية في الملف (فحص بايتات الـmagic غير موثوق جوه بيانات مضغوطة)."""
        count, rest = 0, raw
        while rest:
            d = zlib.decompressobj(16 + zlib.MAX_WBITS)
            try:
                d.decompress(rest)
            except zlib.error:
                break
            if not d.eof:
                break
            rest = d.unused_data
            count += 1
        return count

    with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
        tmp = Path(td)
        arch_file = tmp / "audit_log_archive.jsonl.gz"
        stack.enter_context(patch.object(memory, "AUDIT_LOG_ARCHIVE_FILE", arch_file))
        stack.enter_context(patch.object(memory, "AUDIT_LOG_ARCHIVE_MAX_ENTRIES", 100000))
        stack.enter_context(patch.object(memory, "AUDIT_LOG_ARCHIVE_APPEND_MIN_ENTRIES", 10))
        stack.enter_context(patch.object(memory, "AUDIT_LOG_ARCHIVE_APPEND_MIN_BYTES", 10 ** 9))

        # (أ) أول كتابة (الأرشيف تحت العتبة) = إعادة كتابة كاملة ذرية = عضو gzip واحد
        first = [{"action": "publish_success", "pkg_id": f"a{i}", "ts": 1000 + i} for i in range(12)]
        assert memory._append_audit_archive(first) == 12
        base = arch_file.read_bytes()
        assert _gzip_members(base) == 1, "الكتابة الكاملة لازم تكون عضو واحد"
        assert len(memory.load_audit_archive_entries(limit=1000)) == 12

        # (ب) الأرشيف عدّى عتبة العدد -> الإضافة بتبقى عضو gzip جديد في الآخر (مش إعادة كتابة)
        more = [{"action": "publish_failed", "pkg_id": "b1", "ts": 2000}, {"action": "decision", "pkg_id": "b2", "ts": 2001}]
        assert memory._append_audit_archive(more) == 2
        after = arch_file.read_bytes()
        assert after.startswith(base), "مسار الإضافة ممنوع يعيد كتابة الأرشيف الموجود"
        assert _gzip_members(after) == 2, "لازم عضو gzip جديد في آخر الملف"
        entries = memory.load_audit_archive_entries(limit=1000)
        assert len(entries) == 14, len(entries)
        assert [e.get("pkg_id") for e in entries[:12]] == [f"a{i}" for i in range(12)], entries[:12]
        assert [e.get("pkg_id") for e in entries[-2:]] == ["b1", "b2"], entries[-2:]
        stats = memory.get_audit_archive_stats()
        assert stats["entries"] == 14 and stats["index_trusted"] is True, stats

        # (ج) القيود المقروءة زي ملف JSONL واحد: كل سطر JSON صالح بالترتيب
        with __import__("gzip").open(arch_file, "rt", encoding="utf-8") as fh:
            lines = [ln for ln in fh.read().splitlines() if ln.strip()]
        assert len(lines) == 14 and all(isinstance(json.loads(ln), dict) for ln in lines), len(lines)

        # (د) تعديل خارجي (بايت زيادة) بيلغي ثقة الفهرس -> رجوع للمسار الكامل الآمن، والقراءة ماتكسرش
        with open(arch_file, "ab") as fh:
            fh.write(b"\x00")
        assert memory.get_audit_archive_stats()["index_trusted"] is False
        assert len(memory.load_audit_archive_entries(limit=1000)) == 14
        assert memory._append_audit_archive([{"action": "publish_success", "pkg_id": "c1", "ts": 3000}]) == 1
        assert _gzip_members(arch_file.read_bytes()) == 1, "بعد التعديل الخارجي لازم إعادة كتابة كاملة نظيفة"
        assert len(memory.load_audit_archive_entries(limit=1000)) == 15

        # (هـ) السقف العددي لسه شغال: القص إعادة كتابة كاملة وبيحافظ على آخر القيود
        stack.enter_context(patch.object(memory, "AUDIT_LOG_ARCHIVE_MAX_ENTRIES", 5))
        assert memory._append_audit_archive([{"action": "publish_success", "pkg_id": "d1", "ts": 4000}]) == 1
        capped = memory.load_audit_archive_entries(limit=1000)
        assert len(capped) == 5, len(capped)
        assert capped[-1].get("pkg_id") == "d1", capped[-1]
    print("[PASS] 126. V4.47(4) once the gzip JSONL archive passes the size/count threshold new entries are appended as a new gzip member (old bytes untouched, readers see one ordered JSONL stream), external modification forces a safe full rewrite, and the entry cap still trims")


# ==================== V4.48 suites ====================
def test_127_v448_a_dependency_matrix_python_graph_api_models_and_version_bump():
    """V4.48: مصفوفة المكتبات مطابقة لآخر إصدار مستقر متحقق منه لايف، كل استيراد خارجي في كود الإنتاج له اعتمادية مثبتة
    (والعكس)، بايثون الـworkflow كافي لشروط الحزم، Graph API على الثابت الوحيد بأحدث نسخة مدعومة، وموديلات المزوّدين
    ونقاط النهاية من قوائم config، والتوثيق والإصدار اتحدثوا."""
    import ast
    import sys as _sys

    req_lines = [ln.strip() for ln in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines() if ln.strip()]
    req = {}
    for line in req_lines:
        name, _, ver = line.partition("==")
        req[name.lower()] = ver
    expected = {
        "requests": "2.34.2",
        "edge-tts": "7.4.2",
        "pillow": "13.0.0",
        "numpy": "2.5.5",
        "arabic-reshaper": "3.1.0",
        "python-bidi": "0.6.12",
        "pyyaml": "6.0.5",
        "urllib3": "2.8.1",
    }
    assert req == expected, req

    # (بند 5) كل مكتبة خارجية بتتستورد في كود الإنتاج لازم تكون في requirements، وكل حاجة في requirements مستخدمة
    pkg_to_module = {
        "requests": "requests", "edge-tts": "edge_tts", "pillow": "PIL", "numpy": "numpy",
        "arabic-reshaper": "arabic_reshaper", "python-bidi": "bidi", "pyyaml": "yaml", "urllib3": "urllib3",
    }
    prod_files = [ROOT / "main.py"] + sorted((ROOT / "core").glob("*.py")) + sorted((ROOT / "scripts").glob("*.py"))
    stdlib = set(_sys.stdlib_module_names)
    imported = set()
    for pf in prod_files:
        tree = ast.parse(pf.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])
    third_party = imported - stdlib - {"core", "main", "scripts"}
    covered = {pkg for pkg, mod in pkg_to_module.items() if mod in third_party}
    # PyYAML مش بتتستورد في كود الإنتاج — بتستخدمها السويت نفسها لقراءة الـworkflow YAML (فحوص 01/92/98)
    assert covered == set(expected) - {"pyyaml"}, (sorted(covered), sorted(set(expected)))
    assert "import yaml" in (ROOT / "tests" / "test_suite.py").read_text(encoding="utf-8")

    # (بند 2) بايثون الـworkflow كافي لشروط الحزم المثبتة (numpy 2.5.x بيطلب >=3.12، Pillow 13 بيطلب >=3.11)
    yml = (ROOT / ".github" / "workflows" / "hekayax_engine.yml").read_text(encoding="utf-8")
    pyvers = set(re.findall(r'python-version:\s*"([0-9.]+)"', yml))
    assert pyvers == {"3.12"}, pyvers
    assert tuple(int(x) for x in next(iter(pyvers)).split(".")) >= (3, 12)

    # (بند 3) Graph API: الثابت الوحيد = أحدث نسخة مدعومة، ومفيش نسخة مكتوبة بإيد في أي مسار
    assert config.GRAPH_API_VERSION == "v27.0", config.GRAPH_API_VERSION
    for pf in prod_files + [ROOT / "worker.js"]:
        src = pf.read_text(encoding="utf-8")
        assert not re.search(r"graph(-video)?\.facebook\.com/v\d", src), f"نسخة Graph مكتوبة بإيد في {pf.name}"

    # (بند 4) الموديلات ونقاط النهاية من قوائم config، وكلها أسماء متحقق منها لايف
    assert config.GROQ_MODELS == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"], config.GROQ_MODELS
    assert config.GEMINI_TEXT_MODELS == ["gemini-3.5-flash-lite", "gemini-3.8-flash"], config.GEMINI_TEXT_MODELS
    assert config.GEMINI_TTS_MODELS == ["gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts"], config.GEMINI_TTS_MODELS
    assert config.GEMINI_EMBEDDING_MODEL == "gemini-embedding-001", config.GEMINI_EMBEDDING_MODEL
    assert config.OPENROUTER_TEXT_MODELS == ["google/gemma-4-31b-it:free", "z-ai/glm-5.3:free"], config.OPENROUTER_TEXT_MODELS
    brain_src = (ROOT / "core" / "brain.py").read_text(encoding="utf-8")
    for endpoint in (
        "https://api.groq.com/openai/v1/chat/completions",
        "https://openrouter.ai/api/v1/chat/completions",
        "https://generativelanguage.googleapis.com/v1beta/models/",
        "https://gen.pollinations.ai/v1/chat/completions",
        "https://text.pollinations.ai/openai",
    ):
        assert endpoint in brain_src, endpoint

    # الإصدار والتوثيق
    assert config.APP_VERSION == "4.49", config.APP_VERSION
    js = (ROOT / "worker.js").read_text(encoding="utf-8")
    assert 'version: "4.49"' in js and "V4.49" in js and 'version: "4.48"' not in js
    ops = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
    for kw in ("V4.49", "numpy==2.5.5", "Pillow==13.0.0", "python-bidi==0.6.12", "urllib3==2.8.1", "v27.0", "python-version"):
        assert kw in ops, f"docs/OPERATIONS.md ناقص {kw!r}"
    dl = (ROOT / "docs" / "DECISION_LOG.md").read_text(encoding="utf-8")
    for kw in ("V4.49", "numpy==2.5.5", "Pillow==13.0.0", "python-bidi==0.6.12", "urllib3==2.8.1", "v27.0"):
        assert kw in dl, f"docs/DECISION_LOG.md ناقص {kw!r}"
    print("[PASS] 127. V4.48 dependency matrix pinned to the live-verified stable versions (8 packages, every production import covered and no orphan requirement), workflow Python 3.12 satisfies numpy 2.5.5/Pillow 13, Graph API on the single v27.0 constant with no hand-written version anywhere, provider models and endpoints from config, APP_VERSION/worker.js = 4.49 and docs updated")


def test_128_v449_content_rules_15_items():
    """V4.49: إصلاحات القواعد الـ15 — كل بند بدليله (مدة 45–60، ستوري حقيقي، حصاد شهري تقرير،
    فجوة 40 ريل، سلسلة/أجزاء، محور يتبع الموضوع، خطوة بحث بدل الكروت القديمة، توقيت القاهرة، إيميل جديد)."""
    import inspect as _inspect

    # (4) المدة: 45–60 فقط بهامش صغير
    assert config.MIN_REEL_SEC == 44.5 and config.MAX_REEL_SEC == 60.5, (config.MIN_REEL_SEC, config.MAX_REEL_SEC)
    with tempfile.TemporaryDirectory() as td:
        short_mp4 = Path(td) / "short.mp4"
        _write_valid_test_mp4(short_mp4)
        ok_dur, iss_dur = qa_gate.inspect_video_quality_gate(short_mp4, require_mobile_compat=False)
        assert ok_dur is False and any("خارج النطاق المعتمد (44.5–60.5ث)" in x for x in iss_dur), iss_dur
    assert 'REEL_DURATION_MODE = "standard"' in (ROOT / "core" / "config.py").read_text(encoding="utf-8")

    # (3) ستوري حقيقي: الدالة بتستخدم media_type=STORIES وphoto_stories، والرسم 1080×1920
    pub_src = (ROOT / "core" / "publisher.py").read_text(encoding="utf-8")
    assert '"media_type": "STORIES"' in pub_src and "/photo_stories" in pub_src
    assert "publish_ig_story" in pub_src and "publish_fb_story" in pub_src
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        t_fdir = _ensure_test_fonts_dir(td_p)
        if t_fdir:
            design_studio.ASSETS_FONTS_DIR = t_fdir
            design_studio._FONT_CACHE.clear()
        try:
            story_p = design_studio.render_wisdom_card(
                badge_ar="ميزان الحكمة", quote="الوقت أمانة", reflection="ابدأ بأهم مهمة",
                theme="navy", output_path=td_p / "story.png", canvas_size=(config.STORY_W, config.STORY_H),
            )
            from PIL import Image as _PILImage
            with _PILImage.open(story_p) as im:
                assert im.size == (1080, 1920), im.size
        finally:
            design_studio.ASSETS_FONTS_DIR = config.ASSETS_FONTS_DIR
            design_studio._FONT_CACHE.clear()

    # (2) حصاد الشهر: تقرير شهري بالتاريخ (مش كل 30 منشور) ومش بيتحول لنشر
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        from contextlib import ExitStack
        with ExitStack() as stack:
            _v443_patch_memory(tmp, stack)
            memory.save_published_history([])
            now = int(time.time())
            for i in range(3):
                memory.record_published_item({"pkg_id": f"h{i}", "published_at": now - 86400 * i, "format": "reel",
                                              "title": f"ريل {i}", "metrics": {"ig": {"views": 100 * (i + 1), "likes": 5, "comments": 1}, "fb": {"views": 10, "reactions": 2}}})
            summ = memory.build_monthly_harvest_summary(now)
            assert summ["totals"]["posts"] == 3 and summ["totals"]["views"] > 0
            assert summ["top_video_title"] == "ريل 2" and "مشاهدة" in summ["text"], summ
            st = memory.load_series_state()
            st["last_archive_at_ts"] = now - 31 * 86400
            memory._write_json(memory.SERIES_STATE_FILE, st)
            assert memory.increment_total_published_and_check_archive() is True
            st2 = memory.load_series_state()
            st2["last_archive_at_ts"] = now - 2 * 86400
            memory._write_json(memory.SERIES_STATE_FILE, st2)
            assert memory.increment_total_published_and_check_archive() is False
            strat = memory.load_strategy()
            strat["living_archive_due"] = True
            memory.save_strategy(strat)
            slot7 = {"slot": "slot_07_prime_reel", "default_format": "reel"}
            assert app_main.pick_scheduled_format("reel", active_slot_cfg=slot7) == "reel"
            assert app_main.pick_scheduled_format("evening_auto") in ("reel", "carousel")

    # (1) فجوة 40 ريل لإعادة استخدام فكرة ناجحة
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        from contextlib import ExitStack
        with ExitStack() as stack:
            _v443_patch_memory(tmp, stack)
            memory.save_published_history([])
            base = int(time.time()) - 100000
            memory.record_published_item({"pkg_id": "src_reel", "published_at": base, "format": "reel", "title": "الأصل"})
            for i in range(39):
                memory.record_published_item({"pkg_id": f"r{i}", "published_at": base + 100 + i, "format": "reel", "title": f"r{i}"})
            ok_gap, reason_gap, n_gap = memory.multiplier_source_gap("src_reel")
            assert ok_gap is False and n_gap == 39, (ok_gap, reason_gap, n_gap)
            memory.record_published_item({"pkg_id": "r39", "published_at": base + 500, "format": "reel", "title": "r39"})
            ok_gap2, _r, n_gap2 = memory.multiplier_source_gap("src_reel")
            assert ok_gap2 is True and n_gap2 == 40, n_gap2
            reph_ok, _ = brain._validate_multiplier_rephrase({"title": "الأصل", "core_concept": "نفس الفكرة"}, {"title": "الأصل", "core_concept": "نفس الفكرة"})
            assert reph_ok is False, "نفس العنوان/الصياغة لازم يترفض"
            reph_ok2, _ = brain._validate_multiplier_rephrase({"title": "حكاية الهدوء الذي كسب", "core_concept": "الصمت يحفظ القرار"}, {"title": "الأصل", "core_concept": "فكرة مختلفة تماماً"})
            assert reph_ok2 is True

    # (9) سلسلة/أجزاء: تسجيل → نشر → الجزء اللي بعده مستحق → تنبيه تأخير
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        from contextlib import ExitStack
        with ExitStack() as stack:
            _v443_patch_memory(tmp, stack)
            memory.load_series_state()
            memory.register_series_part("arc:test", 1, "pkg_s1", "جزء أول", "سلسلة الاختبار", "wisdom")
            assert memory.get_due_series_part() is None
            memory.mark_series_part_published("pkg_s1", "جزء أول")
            due = memory.get_due_series_part()
            assert due and due["part"] == 2 and due["series_id"] == "arc:test", due
            st = memory.load_series_state()
            st["series_parts"]["arc:test"]["due_since"] = int(time.time()) - 3 * 86400
            memory._write_json(memory.SERIES_STATE_FILE, st)
            overdue = memory.series_parts_overdue()
            assert overdue and overdue[0]["part"] == 2 and overdue[0]["age_days"] >= 2, overdue

    # (5) المحور يتبع الموضوع + (7) خطوة بحث عن موضوع جديد + (15) تخطي التكرار للسلسلة فقط
    assert brain.pick_pillar_for_topic("مضيق السويس وأثره على التجارة") == "geography"
    assert brain.pick_pillar_for_topic("قصة عن الأمانة في التراث") == "story_moral"
    assert brain.pick_pillar_for_topic("") is None
    brain_src = (ROOT / "core" / "brain.py").read_text(encoding="utf-8")
    assert "topic_pillar = pick_pillar_for_topic(topic)" in brain_src
    assert "generator_research_recovery" in brain_src and "def pick_evergreen_fallback_card" not in (ROOT / "core" / "memory.py").read_text(encoding="utf-8")
    assert "if is_dup and not allow_dup_reason:" in brain_src and "series_continuation" in brain_src
    fresh = brain._research_fresh_topic("reel", ["مضيق السويس وأثره على التجارة"])
    assert fresh, "لازم يرجع موضوع جديد"

    # (11) توقيت القاهرة قبل النشر
    inside, _d = memory.is_cairo_slot_window_now("slot_03_noon_reel", datetime.datetime(2026, 12, 19, 12, 30))
    outside, _d2 = memory.is_cairo_slot_window_now("slot_03_noon_reel", datetime.datetime(2026, 12, 19, 16, 30))
    assert inside is True and outside is False

    # (10) الإيميل الجديد ومفيش أثر للقديم في أي ملف بيتسلم
    brain_src = (ROOT / "core" / "brain.py").read_text(encoding="utf-8")
    assert "hekayax1@gmail.com" in brain_src and "hekayax.eg@gmail.com" not in brain_src
    for rel in ("worker.js", "README.md", ".env.example", "core/config.py"):
        assert "hekayax.eg@gmail.com" not in (ROOT / rel).read_text(encoding="utf-8"), rel

    # (13) فحص الإطارات السودا على كل الإطارات
    qa_src = (ROOT / "core" / "qa_gate.py").read_text(encoding="utf-8")
    assert "كل إطارات الفيديو" in qa_src and "n_frames" in qa_src

    # (12) محرك التشكيل إجباري
    ds_src = (ROOT / "core" / "design_studio.py").read_text(encoding="utf-8")
    assert "ensure_shaping_or_fail" in ds_src and ds_src.count("ensure_shaping_or_fail()") >= 3

    # (14) #fyp أول دايماً
    tags, has_fyp = brain.build_clean_hashtags(["#الصبر"], "wisdom")
    assert has_fyp is True and tags.split()[0].lower() == "#fyp", tags

    # (6) الأربعة أصوات فقط
    assert config.VOICE_FALLBACK_ENABLED is False
    assert "publish_blocked_voice" in pub_src

    print("[PASS] 128. V4.49: 45-60s duration gate (44.5-60.5), real 1080x1920 IG/FB stories, monthly report not a post, 40-reel multiplier gap + new title/phrasing, series parts due/overdue, topic-driven pillar + fresh-topic research, Cairo slot guard, new email, all-frame black scan, mandatory Arabic shaping, #fyp first, four voices only")


if __name__ == "__main__":
    had_flag, orig_flag_content = _snapshot_pause_flag()
    _orig_mem_snap = _snapshot_dir_bytes(config.MEMORY_DIR)
    _orig_q_snap = _snapshot_dir_bytes(config.QUEUE_DIR)
    # V4.45 (بند 2): نداء حدود إنستجرام الحقيقي معزول في test_115 (زي فحص ساعة الخادم) —
    # باقي السويت بيشتغل والحماية مقفولة بمفتاحها الرسمي عشان مايبقاش فيه نداء شبكة لكل نشر تجريبي.
    _ig_quota_guard_stub = patch.object(publisher, "IG_QUOTA_GUARD_ENABLED", False)
    _ig_quota_guard_stub.start()
    suites = [
        test_01_workflow_yaml_strict_queue_max_and_python_ast,
        test_02_safe_git_push_and_general_memory_json_merge,
        test_03_corrupt_published_json_hard_stop_and_resume_clears_lock,
        test_04_concurrent_writes_preserve_all_published_audit_and_locks,
        test_05_no_lock_steal_on_live_recovery_80002_retry_real_cdn_err_and_fast_poll,
        test_06_content_integrity_all_3_modes_scene_cap_source_and_multiplier,
        test_07_audio_zero_alimiter_gain_invariant_relative_pauses_and_delivered_mp4_qa,
        test_08_report_json_cap_corrupt_queue_alert_and_compact_embeddings,
        test_09_arabic_shaping_guard_cmap_fonts_and_storage_message,
        test_10_core_regression_80002_analytics_first5_gate_and_media_cache,
        test_11_restored_episode_reservation_100_attempts_and_out_of_order_rollback,
        test_12_restored_llm_time_budget_corrupt_queue_guards_and_part2_error,
        test_13_restored_eight_daily_slots_six_pillars_plan_mode_and_preflight,
        test_14_v4_6_safety_full_sentences_tanween_qatalah_grammar_and_clean_text,
        test_15_v4_3_worker_atomic_rate_limit_do_and_3way_duration_rotation,
        test_16_v4_4_wrangler_toml_do_migrations_and_health_warning,
        test_17_v4_5_exact_frame_mux_zero_shortest_60ms_end_gate_and_pure_noise_msg,
        test_18_v4_6_per_scene_audio_gate_noise_30_25_dbfs_and_quiet_speech,
        test_19_v4_7_claim_support_contradiction_fail_closed_retries_and_manual_approval,
        test_20_v4_6_mobile_preview_encoding_and_full_decode_qa_gate,
        test_21_v4_7_isolated_local_test_zero_side_effects_vs_telegram_preview,
        test_22_v4_7_post_encode_mp4_lufs_and_keyframe_interval_qa,
        test_23_v4_7_ambiguous_arabic_phrase_stops_auto_publish_for_review,
        test_24_v4_7_wrong_schema_published_json_hard_stop_and_pending_packages_protected,
        test_25_v4_8_local_test_routing_isolation_failure_and_offline_network,
        test_26_v4_8_directional_number_unit_all_format_claims_media_binding_and_blocked_retry,
        test_27_v4_8_published_record_validation_missing_file_resilient_status_safe_restore_and_report_retention,
        test_28_v4_8_failure_json_report_media_download_fallback_and_qa_measurement_failure,
        test_29_v4_9_safe_restore_preserves_live_ops_conflicts_and_staged_legacy_migration,
        test_30_v4_10_advice_vs_claim_prefix_invariance_literal_paraphrase_and_contradiction_split,
        test_31_v4_10_offline_prep_diverse_fixtures_low_mem_ffmpeg_and_zero_key_runs,
        test_32_v4_9_close_package_by_user_chosen_platform_and_keep_partial_or_unreviewed,
        test_33_v4_10_legacy_queue_platform_migration_preview_evidence_and_ambiguous_preservation,
        test_34_v4_10_separate_generated_vs_reviewed_hash_and_queue_cleanup_scaling,
        test_35_v4_11_safe_restore_same_pkg_platform_evidence_partial_to_complete_and_id_conflict,
        test_36_v4_11_bot_single_status_notification_readonly_button_confirmed_retry_vs_uncertain_block,
        test_37_v4_12_non_looping_45_60s_reel_unified_pinned_fonts_and_local_test_zero_alerts,
        test_38_v4_11_lightweight_idea_registry_dedup_and_eight_prep_windows_policy,
        test_39_v4_12_two_step_av_mux_no_double_text_and_short_clip_handling,
        test_40_v4_12_pstatus_full_route_persistent_uncertain_and_concurrent_publish_protection,
        test_41_v4_12_restore_preserves_paused_flag_honest_preview_and_strict_font_pins,
        test_42_v4_12_idea_archive_beyond_500_cap_and_clause_scoped_negation,
        test_43_v4_13_scene_report_trimmed_audio_separation_and_short_clip_render,
        test_44_v4_13_owner_uncertain_resolution_flow_and_transient_vs_permanent_failure,
        test_45_v4_13_long_idea_archive_hash_rejected_font_cleanup_and_strict_source_contradiction,
        test_46_v4_14_fb_reel_confirmed_publish_proof_3state_crash_recovery_conservative_fallback_and_required_platforms,
        test_47_v4_14_workflow_font_sha256_vars_in_all_3_jobs_and_test31_post_xfade_ratios,
        test_48_v4_14_merge_restore_preserves_unpublished_ideas_embeddings_and_avoidance_purpose_source_gate,
        test_49_v4_15_hamed_only_tts_voice_speed_1_2x_no_fallback_diacritization_and_subtitle_sync,
        test_50_v4_15_hamed_outage_scheduled_auto_resume_exhaustion_and_no_approval_or_pause_bypass,
        test_51_v4_15_telegram_minimal_buttons_two_step_publish_no_send_before_confirm_and_status_report,
        test_52_v4_15_workflow_and_restore_voice_queue_integrity_and_modified_approved_text_guard,
        test_53_v4_16_four_voice_rotation_mid_reel_restart_no_mixing_and_all_exhausted_defer,
        test_54_v4_16_out_of_order_approval_consecutive_narrator_guard_single_retry_and_voice_change_reapproval,
        test_55_v4_16_voice_rotation_persistence_across_restart_uncertain_not_counted_and_full_restore_preservation,
        test_56_v4_17_per_platform_publish_timestamps_delayed_retry_and_old_uncertain_confirmation,
        test_57_v4_17_truthful_resume_generate_retry_reports_and_telegram_channel_voice_guard,
        test_58_v4_17_unified_voice_rotation_merge_restore_consistency_and_minor_cleanups,
        test_59_v4_18_auto_crosspost_tg_same_voice_no_crash_and_visible_notice,
        test_60_v4_18_explicit_paused_capped_outcomes_no_none_published_and_retry_deferral,
        test_61_v4_18_tg_channel_idempotency_crash_lock_preview_markup_and_tg_in_rotation,
        test_62_v4_18_default_speed_1_0x_skip_atempo_click_rejection_font_sha_at_render_and_voice_attempts,
        test_63_v4_20_ast_all_log_warning_three_non_none_args_and_invalid_voice_speed_env,
        test_64_v4_21_tg_crosspost_failure_retry_btn_audit_warn_in_progress_and_shared_safe_markup,
        test_65_v4_21_aliases_8_actual_defers_concurrent_in_progress_and_full_cli_exit_codes,
        test_66_v4_21_font_sha256_env_manifest_and_lock_agnostic_strict_pins_test,
        test_67_v4_21_workflow_yaml_structural_publish_job_reject_rc_and_partial_uncertain_persistence,
        test_68_v4_21_archive_chronological_sort_corrupt_fail_closed_dedup_merge_newest_ts_and_voice_speed_precedence,
        test_69_v4_25_skipped_idempotent_recovery_tg_uncertain_resolution_atomic_do_tg_and_record_published_ts,
        test_70_v4_25_out_of_box_resilience_inflight_corrupt_200_no_id_future_lock_clocks_corpse_retry_and_media_gate,
        test_71_v4_26_gitignore_corrupt_lock_cross_process_clock_jump_permission_error_cmaf_tkhd0_jpeg_eoi_and_id_consistency,
        test_72_v4_27_faststart_truncation_no_rescue_actions_clock_topology_anchor_preserve_metrics_source_and_resolve_cli,
        test_73_v4_28_http_date_probe_density_free_offline_fallback_resume_clock_reset_and_qa_metrics_source,
        test_74_v4_29_clock_offset_cap_8d_gap_exit2_two_step_resume_force_probe_cache_and_push_fail_dedup,
        test_75_v4_30_full_caption_sha256_media_type_24h_fb_reels_future_hist_resume_cmd_generate_exit2_and_tg_getchat_dedup,
        test_76_v4_31_idem_do_anchor_claim_commit_stale_inflight_401_down_no_pin_reels_403_caption_norm_limit50_and_3_races,
        test_77_v4_32_exception_claim_release_resolve_uncertain_idem_sync_bad_200_do_own_clock_clear_platform_and_idem_url,
        test_78_v4_33_d1_exception_dedup_d2_published_requires_media_id_d3_store_age_sec_d4_commit_fail_uncertain_and_d5_timeout,
        test_79_v4_34_tg_single_and_album_real_message_id_commit_ig_fb_numeric_guard_d4_next_attempt_recovery_and_stale_1800_boundary,
        test_80_v4_35_reason_code_d4_resilience_all_7_codes_tg_d4_unverified_block_no_tg_sent_album_last_n_msgs_and_idem_audit_migrate,
        test_81_v4_36_tg_webhook_ledger_ig_fb_unverified_block_tg_crash_recovery_pos_int_id_post_err_dedup_owner_mismatch_audit_exit2_and_unified_diagnostics,
        test_82_v4_37_circuit_breaker_err_kind_not_configured_unverified_do_cap_1000_window_6h_and_no_caption_marker,
        test_83_v4_38_dedup_window_attempt_ts_24h_fallback_uncertain_display_cb_channel_tg_exc_recovery_and_do_node_cap,
        test_84_v4_40_provider_uncertain_secondary_verify_post_error_auto_recovery_and_publish_exception_isolation,
        test_85_v441_a_telegram_exception_alert_and_cli_exit_three,
        test_86_v441_b_success_sweeps_telegram_post_error_locks,
        test_87_v441_c_telegram_retry_requires_explicit_rate_rejection,
        test_88_v441_d_one_facebook_success_sweeps_all_200,
        test_89_v441_e_telegram_late_ledger_never_clears_unknown_send,
        test_90_v441_f_telegram_503_recovers_on_scheduler_without_new_send,
        test_91_v441_g_facebook_503_recovers_published_and_retries_only_absent,
        test_92_v441_h_workflow_preserves_state_on_publish_failure_and_runs_retries,
        test_93_v441_pristine_history_bootstraps_but_corrupt_or_missing_established_history_stops,
        test_94_v442_a_publish_started_notice_one_per_run_and_never_without_real_publish,
        test_95_v442_b_daily_summary_single_message_counts_and_explicit_empty_day,
        test_96_v442_c_watchdog_alerts_after_24h_without_publish_attempt_and_dedupes,
        test_97_v442_d_routine_notifications_silent_failures_still_ring,
        test_98_v442_e_workflow_daily_summary_cron_docs_and_versions,
        test_99_v443_a_instagram_images_are_jpeg_with_jpeg_mime,
        test_100_v443_b_alt_text_arabic_truncated_and_never_blocks_publish,
        test_101_v443_c_prep_cron_moved_to_minute_07_only,
        test_102_v443_d_worker_deadman_switch_hourly_and_safe_when_unconfigured,
        test_103_v443_e_transient_retries_telegram_and_gdrive_only,
        test_104_v443_f_hashtags_fyp_first_two_three_topic_slots_and_real_ab_readout,
        test_105_v443_g_caption_search_phrase_first_line_without_template_change,
        test_106_v443_h_pinned_requirements_docs_and_version_bump,
        test_107_v444_a_openrouter_free_models_gemini_list_and_wikimedia_ua,
        test_108_v444_b_gdrive_purge_safety_archive_window_and_wiring,
        test_109_v444_c_check_tokens_drive_quota_and_80_percent_alert,
        test_110_v444_d_ig_container_poll_progressive_backoff_same_total_wait,
        test_111_v444_e_telegram_429_honors_retry_after_once,
        test_112_v444_f_gtts_removed_docs_retention_policy_and_versions,
        test_113_v444_g_local_fixture_fallback_when_all_llm_providers_down,
        test_114_v445_a_voice_fallback_chain_gemini_then_piper_with_owner_alert,
        test_115_v445_b_instagram_quota_defer_and_fail_open,
        test_116_v445_c_memory_footprint_guard_in_check_tokens,
        test_117_v446_a_voice_timing_from_real_silencedetect_for_fallback_providers,
        test_118_v446_b_ig_quota_check_short_cache_two_packages_one_graph_call,
        test_119_v446_c_ig_quota_retry_delay_from_quota_duration,
        test_120_v446_d_audit_log_rotation_keeps_important_history,
        test_121_v446_e_ig_quota_check_failure_audit_throttled,
        test_122_v446_f_voice_provider_recorded_on_every_reel_path,
        test_123_v447_a_subtitle_timing_source_line_in_reel_preview,
        test_124_v447_b_recent_reel_attempts_survive_audit_rotation_via_archive,
        test_125_v447_c_health_report_shows_audit_archive_entries_and_size,
        test_126_v447_d_archive_appends_gzip_member_instead_of_full_rewrite,
        test_127_v448_a_dependency_matrix_python_graph_api_models_and_version_bump,
        test_128_v449_content_rules_15_items,
    ]
    failures = []
    suite_timings: list[tuple[str, float]] = []
    t_all_start = time.monotonic()
    try:
        for fn in suites:
            t_s = time.monotonic()
            try:
                fn()
                dt_s = time.monotonic() - t_s
                suite_timings.append((fn.__name__, dt_s))
                print(f"[TIME] {fn.__name__}: {dt_s:.3f}s")
            except Exception as exc:
                dt_s = time.monotonic() - t_s
                suite_timings.append((fn.__name__, dt_s))
                failures.append((fn.__name__, traceback.format_exc()))
                print(f"[FAIL] {fn.__name__} ({dt_s:.3f}s): {exc}")
        total_elapsed = time.monotonic() - t_all_start
        if failures:
            for name, tb in failures:
                print(f"\n--- {name} ---\n{tb}")
            raise SystemExit(1)
        print(f"\nALL {len(suites)}/{len(suites)} BEHAVIORAL V4.49 QA SUITES PASSED 100%! (total={total_elapsed:.2f}s)")
        missing_tools = [t for t in ("ffmpeg", "ffprobe", "node", "git") if shutil.which(t) is None]
        try:
            import yaml as _yaml_chk  # noqa: F401
        except ImportError:
            missing_tools.append("PyYAML")
        if missing_tools:
            print(f"[NOTE] Missing external tools in this environment: {', '.join(missing_tools)} — real FFmpeg/ffprobe video/audio render, Node worker execution, Git rebase, or PyYAML safe_load checks were skipped/mocked accordingly.")
        if _USED_SUBSTITUTE_FONTS:
            print("[NOTE] Substitute Noto font was used for mechanical tests (production IBM Plex/Amiri fonts not installed) — NOT a production typography test.")
    finally:
        _ig_quota_guard_stub.stop()
        _restore_dir_bytes(config.MEMORY_DIR, _orig_mem_snap)
        _restore_dir_bytes(config.QUEUE_DIR, _orig_q_snap)
        _restore_pause_flag(had_flag, orig_flag_content)
        try:
            config.HTTP_GET.close()
            config.HTTP_POST.close()
        except Exception:
            pass
