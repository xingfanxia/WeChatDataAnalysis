#!/usr/bin/env python3
"""Local write-back experiment: one in-place edit on a throwaway clone.

Question: can a real SQLCipher engine apply one in-place text edit to a WeChat
message database such that an independent reader finds everything else
untouched?  Nothing here writes to WeChat's directories: the live database is
only APFS-cloned, and every engine run works on a clone under scratch/.

Run from the repo root. Real data must run under the write sandbox:

  tools/fork/experiments/local-write/run-sandboxed.sh experiment.py run --db message_10.db
  tools/fork/experiments/local-write/run-sandboxed.sh experiment.py run --synthetic
  uv run --no-sync python tools/fork/experiments/local-write/experiment.py run --synthetic

Steps
  snapshot   APFS clone of <db_storage>/message/<db> plus -wal and -shm
  baseline   strict pure-Python decrypt of the snapshot (main + committed WAL)
  precheck   clone -> sqlcipher PRAGMA cipher_integrity_check
  control    clone -> sqlcipher open, SELECT count(*) FROM sqlite_master, close
  edit       clone -> BEGIN IMMEDIATE; UPDATE one message_content; COMMIT; close
  edit-wal   clone -> same UPDATE, engine SIGKILLed right after COMMIT (edit stays in the WAL),
             then reopened by the engine (recovery)
  verify     strict decrypt of every state, header/page/schema/row comparisons with baseline

Output: a numbers-only JSON report under scratch/reports/local-write-exp/ and the
result tables on stdout. The run dir (clones, decrypted copies) is deleted at the
end unless --keep is given.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import time
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lwexp_common as lw  # noqa: E402  (first: redirects app log dirs)
import lwexp_sandbox as ls  # noqa: E402
import lwexp_verify as lv  # noqa: E402
from lwexp_summary import print_summary, summary_rows  # noqa: E402

NEW_TEXT = "[lwexp] synthetic edit"
PS = lv.PAGE_SIZE


# -- synthetic source ------------------------------------------------------------
def build_synthetic(live_dir: Path, marker: Path) -> tuple[Path, str, str]:
    """A WeChat-shaped encrypted message db (random raw key) with a committed,
    not yet checkpointed WAL, built by sqlcipher itself. No real data."""

    lw.assert_scratch(live_dir)
    live_dir.mkdir(parents=True, exist_ok=True)
    key_hex, salt = os.urandom(32).hex(), os.urandom(16)
    db = live_dir / "message_0.db"
    owner, friend, other = "lwexp_synthetic_owner", "lwexp_synthetic_friend", "lwexp_synthetic_group@chatroom"
    create = f".output /dev/null\nPRAGMA key = \"x'{key_hex}{salt.hex()}'\";\nPRAGMA cipher_page_size = 4096;\n.output"
    statements = [
        "PRAGMA journal_mode = WAL",
        "CREATE TABLE Name2Id(user_name TEXT PRIMARY KEY, is_session INTEGER)",
        f"INSERT INTO Name2Id(user_name, is_session) VALUES ('{owner}', 1), ('{friend}', 1), ('{other}', 1)",
        "CREATE TABLE TimeStamp(timestamp INTEGER)",
        "INSERT INTO TimeStamp VALUES (1700000000)",
    ]
    for username in (friend, other):
        table = "Msg_" + hashlib.md5(username.encode()).hexdigest()
        statements += [
            f'CREATE TABLE "{table}"(local_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, local_type INTEGER, '
            "sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER, status INTEGER, upload_status INTEGER, "
            "download_status INTEGER, server_seq INTEGER, origin_source INTEGER, source TEXT, message_content TEXT, "
            "compress_content TEXT, packed_info_data BLOB, WCDB_CT_message_content INTEGER DEFAULT NULL, "
            "WCDB_CT_source INTEGER DEFAULT NULL)",
            f'CREATE INDEX "{table}_SENDERID" ON "{table}"(real_sender_id)',
            f'CREATE INDEX "{table}_SERVERID" ON "{table}"(server_id)',
            f'CREATE INDEX "{table}_SORTSEQ" ON "{table}"(sort_seq)',
            f'CREATE INDEX "{table}_TYPE_SEQ" ON "{table}"(local_type, sort_seq)',
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 3000) "
            f'INSERT INTO "{table}"(server_id, local_type, sort_seq, real_sender_id, create_time, status, '
            "message_content, compress_content, packed_info_data, WCDB_CT_message_content) "
            "SELECT 100000 + i, CASE WHEN i % 7 = 0 THEN 3 ELSE 1 END, 1700000000000 + i, "
            "CASE WHEN i % 2 = 0 THEN 1 ELSE 2 END, 1700000000 + i, 2, "
            "CASE WHEN i % 11 = 0 THEN zeroblob(40) ELSE 'synthetic message ' || i END, "
            "CASE WHEN i % 13 = 0 THEN randomblob(30) ELSE NULL END, "
            "CASE WHEN i % 5 = 0 THEN randomblob(60) ELSE NULL END, "
            "CASE WHEN i % 11 = 0 THEN 4 ELSE 0 END FROM n",
        ]
    lw.run_sql(db, create, statements)
    # Leave a committed but not checkpointed WAL behind, as a live client can.
    first_table = "Msg_" + hashlib.md5(friend.encode()).hexdigest()
    session = lw.EngineSession(db, lw.key_preamble(key_hex, db.read_bytes()[:PS]))
    session.send("BEGIN IMMEDIATE;")
    session.send(
        f'INSERT INTO "{first_table}"(server_id, local_type, real_sender_id, message_content) '
        "VALUES (200001, 1, 1, 'synthetic wal row'), (200002, 1, 2, 'synthetic wal row 2');"
    )
    session.send("COMMIT;")
    session.checkpoint_marker(marker)
    session.kill()
    return db, key_hex, owner


# -- target row ------------------------------------------------------------------
def pick_target(plain: Path, owner: str) -> dict[str, Any]:
    """An owner-sent, uncompressed, short text message that is not its table's newest row."""

    conn = lv.ro_connect(plain)
    try:
        row = conn.execute("SELECT rowid FROM Name2Id WHERE user_name = ?", (owner,)).fetchone()
        if row is None:
            raise lw.ExperimentError("owner not found in Name2Id")
        owner_id = int(row[0])
        tables = [
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name GLOB 'Msg_*' ORDER BY name")
        ]
        for table in tables:
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({lv.q(table)})")}
            if not {"local_id", "local_type", "real_sender_id", "message_content"} <= cols:
                continue
            ct = "WCDB_CT_message_content"
            ct_filter = f"AND ({lv.q(ct)} IS NULL OR {lv.q(ct)} = 0)" if ct in cols else ""
            ids = [
                r[0]
                for r in conn.execute(
                    f"SELECT local_id FROM {lv.q(table)} WHERE local_type = 1 AND real_sender_id = ? "
                    "AND typeof(message_content) = 'text' AND length(message_content) BETWEEN 1 AND 200 "
                    f"{ct_filter} AND local_id < (SELECT max(local_id) FROM {lv.q(table)}) ORDER BY local_id",
                    (owner_id,),
                )
            ]
            if len(ids) < 3:
                continue
            local_id = ids[len(ids) // 2]
            rowid = conn.execute(f"SELECT rowid FROM {lv.q(table)} WHERE local_id = ?", (local_id,)).fetchone()[0]
            ct_value = (
                conn.execute(f"SELECT {lv.q(ct)} FROM {lv.q(table)} WHERE local_id = ?", (local_id,)).fetchone()[0]
                if ct in cols
                else None
            )
            return {
                "table": table,  # private: removed before reporting
                "tableLabel": lw.table_label(table),
                "localId": local_id,
                "rowidEqualsLocalId": rowid == local_id,
                "compressionColumnPresent": ct in cols,
                "compressionFlag": ct_value,
                "candidatesInTable": len(ids),
                "chatTables": len(tables),
                "triggersOnTable": conn.execute(
                    "SELECT count(*) FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ?", (table,)
                ).fetchone()[0],
            }
        raise lw.ExperimentError("no suitable owner-sent text message found")
    finally:
        conn.close()


# -- measurements -------------------------------------------------------------------
def _side_outcome(before: Path, after: Path) -> str:
    if not before.exists():
        return "created" if after.exists() else "absent"
    if not after.exists():
        return "deleted"
    b, a = before.read_bytes(), after.read_bytes()
    if a == b:
        return "unchanged"
    return "truncated" if len(a) < len(b) else "changed"


def file_effects(before_dir: Path, after_dir: Path, name: str) -> dict[str, Any]:
    """What an engine run did to the encrypted files, relative to the snapshot."""

    bm, am = (before_dir / name).read_bytes(), (after_dir / name).read_bytes()
    out: dict[str, Any] = {
        "mainRaw": lv.diff_pages(
            lambda p: bm[(p - 1) * PS : p * PS], len(bm) // PS, lambda p: am[(p - 1) * PS : p * PS], len(am) // PS
        ),
        "page1SaltEqual": bm[:16] == am[:16],
        "page1EncryptedBytes16to100Equal": bm[16:100] == am[16:100],
    }
    for suffix in ("-wal", "-shm"):
        b, a = before_dir / (name + suffix), after_dir / (name + suffix)
        state: dict[str, Any] = {
            "outcome": _side_outcome(b, a),
            "sizeBefore": b.stat().st_size if b.exists() else None,
            "sizeAfter": a.stat().st_size if a.exists() else None,
        }
        if suffix == "-wal":
            state["committedFramesBefore"] = lv.read_committed_wal(b.read_bytes()).committed_frames if b.exists() else 0
            state["committedFramesAfter"] = lv.read_committed_wal(a.read_bytes()).committed_frames if a.exists() else 0
        out[suffix.lstrip("-")] = state
    eb, ea = lv.EncryptedImage.load(before_dir / name), lv.EncryptedImage.load(after_dir / name)
    out["effectiveEncrypted"] = lv.diff_pages(eb.page, eb.page_count, ea.page, ea.page_count)
    return out


def plain_compare(base: lv.PlainCopy, base_digest: dict[str, Any], other: lv.PlainCopy) -> dict[str, Any]:
    pa, na = lv.plain_pages(base.path)
    pb, nb = lv.plain_pages(other.path)
    rows = lv.compare_digests(base_digest, lv.db_digest(other.path))
    return {
        "headerFieldsDiffering": lv.diff_headers(base.header, other.header),
        "plainPages": lv.diff_pages(pa, na, pb, nb),
        "rows": {k: v for k, v in rows.items() if not k.startswith("_")},
        "_differingRaw": rows["_differingRaw"],
        "walCommittedFramesRead": other.wal_committed_frames,
        "strictHmacPagesVerified": other.page_count,
        "plainChecks": lv.plain_checks(other.path),
    }


def edit_expectations(cmp: dict[str, Any], target: dict[str, Any], base: Path, other: Path) -> dict[str, Any]:
    """Only the target row's message_content may differ."""

    raw = cmp["_differingRaw"]
    only_target_table = set(raw) == {target["table"]}
    detail = raw.get(target["table"], {})
    only_target_row = (
        only_target_table
        and detail.get("added") == 0
        and detail.get("removed") == 0
        and detail.get("changed") == [target["localId"]]
    )
    columns = lv.row_column_diff(base, other, target["table"], target["localId"])
    conn = lv.ro_connect(other)
    try:
        value = conn.execute(
            f"SELECT message_content FROM {lv.q(target['table'])} WHERE local_id = ?", (target["localId"],)
        ).fetchone()
    finally:
        conn.close()
    return {
        "tablesDifferingCount": len(raw),
        "onlyTargetTableDiffers": only_target_table,
        "onlyTargetRowDiffers": bool(only_target_row),
        "targetColumnsDiffering": columns,
        "pythonReadsNewValue": bool(value and value[0] == NEW_TEXT),
    }


def engine_checks(db: Path, preamble: str, target: dict[str, Any] | None) -> dict[str, Any]:
    statements = ["PRAGMA cipher_integrity_check", "PRAGMA integrity_check", "PRAGMA foreign_key_check"]
    if target:
        statements.append(
            f"SELECT count(*) AS n FROM {lv.q(target['table'])} WHERE local_id = {int(target['localId'])} "
            f"AND message_content = '{NEW_TEXT}'"
        )
    res = lw.run_sql(db, preamble, statements)
    out = {
        "cipherIntegrityCheckRows": len(res[0]),
        "integrityCheckOk": [list(r.values()) for r in res[1]] == [["ok"]],
        "foreignKeyCheckRows": len(res[2]),
    }
    if target:
        out["engineReadsNewValue"] = res[3][0]["n"] == 1
    return out


# -- run ---------------------------------------------------------------------------------
def run(args: argparse.Namespace) -> int:
    label = "synthetic" if args.synthetic else "real"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = Path(args.out_dir).absolute() if args.out_dir else lw.SCRATCH_DATA / f"run-{stamp}-{label}"
    report_path = Path(args.report).absolute() if args.report else lw.SCRATCH_REPORTS / f"{stamp}-{label}.json"
    lw.assert_scratch(out)
    lw.assert_scratch(report_path)
    if not lw.sqlcipher_available():
        print("sqlcipher not found at", lw.SQLCIPHER, file=sys.stderr)
        return 2

    report: dict[str, Any] = {
        "meta": {
            "mode": label,
            "startedAt": stamp,
            "engine": lw.sqlcipher_version(),
            "pythonSqlite": lv.sqlite3.sqlite_version,
            "newText": NEW_TEXT,
        }
    }
    report["sandbox"] = ls.sandbox_self_test(Path.home())
    if not args.synthetic and not report["sandbox"]["ok"]:
        lw.write_json(report_path, report)
        print("refusing to touch real data: the write sandbox is not in effect (see report)", file=sys.stderr)
        print("report:", report_path)
        return 2

    status = 1
    try:
        out.mkdir(parents=True, exist_ok=True)
        marker = out / "engine.marker"
        if args.synthetic:
            source, key_hex, owner = build_synthetic(out / "live", marker)
        else:
            if not re.fullmatch(r"message_\d+\.db", args.db):
                raise lw.ExperimentError("--db must name a message shard like message_10.db")
            account = lw.load_account(Path(args.key_store), account_index=args.account_index)
            source, key_hex, owner = account.db_storage / "message" / args.db, account.key_hex, account.owner
            report["meta"]["wcdbMaterialFiles"] = sorted(
                p.name.replace(args.db, "<db>") for p in source.parent.glob(args.db + "-*.material")
            )
        name = source.name
        report["meta"]["database"] = name

        snap = out / "snapshot"
        report["snapshot"] = lw.snapshot(source, snap)

        baseline = lv.strict_decrypt(snap / name, key_hex, out / "plain" / "baseline.db")
        base_digest = lv.db_digest(baseline.path)
        target = pick_target(baseline.path, owner)
        master = base_digest["master"]
        report["baseline"] = {
            "keyMode": baseline.key_mode,
            "pageCount": baseline.page_count,
            "mainPages": baseline.main_pages,
            "walCommittedFrames": baseline.wal_committed_frames,
            "header": baseline.header,
            "tables": sum(1 for m in master if m[0] == "table"),
            "chatTables": sum(1 for m in master if m[0] == "table" and m[1].startswith("Msg_")),
            "indexes": sum(1 for m in master if m[0] == "index"),
            "triggers": sum(1 for m in master if m[0] == "trigger"),
            "views": sum(1 for m in master if m[0] == "view"),
            "nonChatTables": sorted(m[1] for m in master if m[0] == "table" and not m[1].startswith("Msg_")),
            "wcdbTables": sorted(m[1] for m in master if m[0] == "table" and m[1].lower().startswith("wcdb")),
            "rows": sum(len(t["rows"]) if t.get("keyed") else sum(t.get("rows", {}).values())
                        for t in base_digest["tables"].values() if not t.get("virtual")),
            "plainChecks": lv.plain_checks(baseline.path),
            "target": {k: v for k, v in target.items() if k != "table"},
        }
        preamble = lw.key_preamble(key_hex, lv.EncryptedImage.load(snap / name).page(1))

        # precheck: cipher_integrity_check on its own clone (the snapshot is never opened)
        pre = out / "precheck"
        lw.clone_set(snap, name, pre)
        res = lw.run_sql(pre / name, preamble, ["PRAGMA cipher_integrity_check", "PRAGMA journal_mode"])
        report["precheck"] = {
            "cipherIntegrityCheckRows": len(res[0]),
            "journalMode": next(iter(res[1][0].values())) if res[1] else None,
            "fileEffects": file_effects(snap, pre, name),
        }
        if report["precheck"]["cipherIntegrityCheckRows"]:
            raise lw.ExperimentError("cipher_integrity_check failed before any change")

        # control: open/close with zero changes
        ctl = out / "control"
        lw.clone_set(snap, name, ctl)
        res = lw.run_sql(ctl / name, preamble, ["SELECT count(*) AS n FROM sqlite_master"])
        control_plain = lv.strict_decrypt(ctl / name, key_hex, out / "plain" / "control.db")
        report["control"] = {
            "schemaObjectsSeenByEngine": res[0][0]["n"],
            "fileEffects": file_effects(snap, ctl, name),
            "plain": plain_compare(baseline, base_digest, control_plain),
        }

        # edit: one UPDATE in one transaction, clean close
        ed = out / "edit"
        lw.clone_set(snap, name, ed)
        update = (
            f"UPDATE {lv.q(target['table'])} SET message_content = '{NEW_TEXT}' "
            f"WHERE local_id = {int(target['localId'])}"
        )
        res = lw.run_sql(ed / name, preamble, ["PRAGMA journal_mode", "BEGIN IMMEDIATE", update,
                                               "SELECT changes() AS n", "COMMIT"])
        after = out / "edit-after-close"
        lw.clone_set(ed, name, after)  # freeze the post-close state before any further engine open
        edited = lv.strict_decrypt(after / name, key_hex, out / "plain" / "edited.db")
        cmp = plain_compare(baseline, base_digest, edited)
        report["edit"] = {
            "journalMode": next(iter(res[0][0].values())) if res[0] else None,
            "rowsChangedByUpdate": res[3][0]["n"],
            "fileEffects": file_effects(snap, after, name),
            "plain": cmp,
            "expectations": edit_expectations(cmp, target, baseline.path, edited.path),
            "engineChecksAfter": engine_checks(ed / name, preamble, target),
        }

        # edit-wal: same UPDATE, engine killed after COMMIT -> edit lives only in the WAL
        if not args.skip_wal_variant:
            ew = out / "edit-wal"
            lw.clone_set(snap, name, ew)
            session = lw.EngineSession(ew / name, preamble)
            session.send("BEGIN IMMEDIATE;")
            session.send(update + ";")
            session.send("COMMIT;")
            session.checkpoint_marker(marker)
            session.kill()
            killed = out / "edit-wal-killed"
            lw.clone_set(ew, name, killed)
            in_wal = lv.strict_decrypt(killed / name, key_hex, out / "plain" / "edit-wal.db")
            cmp_wal = plain_compare(baseline, base_digest, in_wal)
            entry: dict[str, Any] = {
                "fileEffects": file_effects(snap, killed, name),
                "plain": cmp_wal,
                "expectations": edit_expectations(cmp_wal, target, baseline.path, in_wal.path),
            }
            entry["engineChecksAfterRecovery"] = engine_checks(ew / name, preamble, target)
            recovered = lv.strict_decrypt(ew / name, key_hex, out / "plain" / "edit-wal-recovered.db")
            cmp_rec = plain_compare(baseline, base_digest, recovered)
            entry["afterRecovery"] = {
                "fileEffects": file_effects(snap, ew, name),
                "plain": cmp_rec,
                "expectations": edit_expectations(cmp_rec, target, baseline.path, recovered.path),
            }
            report["editWal"] = entry
        status = 0
    except Exception as exc:  # report the failure without private text
        report["error"] = {"type": type(exc).__name__, "message": lw.redact(str(exc)),
                           "where": lw.redact(" | ".join(traceback.format_exc().strip().splitlines()[-5:-1])[:400])}
        status = 1
    finally:
        if not args.keep:
            lw.remove_tree(out)
        report["cleanup"] = {"runDir": str(out.relative_to(lw.REPO)), "runDirExists": out.exists(), "kept": bool(args.keep)}
        _strip_private(report)
        rows = [row for section in summary_rows(report).values() for row in section]
        failed = [check for check, verdict, _detail in rows if verdict == "FAIL"]
        report["verdict"] = {"checks": sum(1 for row in rows if row[1] != "info"), "failed": failed,
                             "error": "error" in report}
        if status == 0 and failed:
            status = 3
        lw.write_json(report_path, report)
    print_summary(report)
    print("verdict:", report["verdict"])
    print("report:", report_path.relative_to(lw.REPO))
    return status


def _strip_private(node: Any) -> None:
    if isinstance(node, dict):
        for key in [k for k in node if k.startswith("_")]:
            del node[key]
        for value in node.values():
            _strip_private(value)
    elif isinstance(node, list):
        for value in node:
            _strip_private(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run", help="snapshot, control, edit and verify")
    p.add_argument("--db", default="message_10.db", help="message shard under <db_storage>/message/ (default message_10.db)")
    p.add_argument("--synthetic", action="store_true", help="use a generated encrypted db instead of real data")
    p.add_argument("--key-store", default=str(lw.REPO / "output" / "account_keys.json"))
    p.add_argument("--account-index", type=int, default=None, help="key-store entry index (default: the one with an output folder)")
    p.add_argument("--out-dir", default=None, help="run dir under scratch/data/local-write-exp/ (deleted unless --keep)")
    p.add_argument("--report", default=None, help="report path under scratch/reports/local-write-exp/")
    p.add_argument("--keep", action="store_true", help="keep clones and decrypted copies (real data: delete them yourself)")
    p.add_argument("--skip-wal-variant", action="store_true", help="skip the kill-after-COMMIT variant")
    s = sub.add_parser("sandbox-test", help="only run the write sandbox self-test")
    args = parser.parse_args(argv)
    if args.command == "sandbox-test":
        result = ls.sandbox_self_test(Path.home())
        for label, probe in result["probes"].items():
            print(f"  {label}: {probe}")
        print("sandboxed:", result["sandboxed"], "ok:", result["ok"], "probe name:", result["probeName"])
        return 0 if result["ok"] else 1
    del s
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
