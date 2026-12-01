"""Result tables (check -> pass/FAIL/info -> numbers) for experiment reports."""

from __future__ import annotations

from typing import Any


def _row(check: str, ok: Any, detail: str) -> tuple[str, str, str]:
    verdict = "info" if ok is None else ("pass" if ok else "FAIL")
    return check, verdict, detail


def summary_rows(report: dict[str, Any]) -> dict[str, list[tuple[str, str, str]]]:
    tables: dict[str, list[tuple[str, str, str]]] = {}
    sandbox = report.get("sandbox", {})
    sandbox_ok = sandbox.get("ok") if (report["meta"]["mode"] == "real" or sandbox.get("sandboxed")) else None
    tables["sandbox"] = [_row("write sandbox self-test", sandbox_ok,
                              f"sandboxed={sandbox.get('sandboxed')} probes={len(sandbox.get('probes', {}))}")]
    if "precheck" in report:
        pre = report["precheck"]
        tables["sandbox"].append(_row("cipher_integrity_check before change", pre["cipherIntegrityCheckRows"] == 0,
                                      f"{pre['cipherIntegrityCheckRows']} rows; journal_mode={pre['journalMode']}"))
    for key, title in (("control", "control (no-op open/close)"), ("edit", "one edit"), ("editWal", "edit kept in WAL")):
        section = report.get(key)
        if not section:
            continue
        rows: list[tuple[str, str, str]] = []
        fx, plain = section["fileEffects"], section["plain"]
        expect_edit = key != "control"
        raw = fx["mainRaw"]
        rows.append(_row("main file pages rewritten (raw encrypted)", None,
                         f"{raw['pagesDiffering']} pages / {raw['bytesDiffering']} bytes; pages {raw['pagesA']}->{raw['pagesB']}"))
        eff = fx["effectiveEncrypted"]
        rows.append(_row("effective encrypted image (main+WAL) pages differing",
                         eff["pagesDiffering"] == 0 if not expect_edit else None,
                         f"{eff['pagesDiffering']} pages / {eff['bytesDiffering']} bytes; pages {eff['pagesA']}->{eff['pagesB']}"))
        rows.append(_row("page 1 salt unchanged", fx["page1SaltEqual"], ""))
        rows.append(_row("page 1 encrypted bytes 16..100 unchanged", None, str(fx["page1EncryptedBytes16to100Equal"])))
        rows.append(_row("-wal", None, f"{fx['wal']['outcome']} (size {fx['wal']['sizeBefore']}->{fx['wal']['sizeAfter']}, "
                                       f"committed frames {fx['wal']['committedFramesBefore']}->{fx['wal']['committedFramesAfter']})"))
        rows.append(_row("-shm", None, f"{fx['shm']['outcome']} (size {fx['shm']['sizeBefore']}->{fx['shm']['sizeAfter']})"))
        rows.append(_row("strict HMAC, every page (pure Python)", True,
                         f"{plain['strictHmacPagesVerified']} pages, {plain['walCommittedFramesRead']} WAL frames read"))
        hdr = plain["headerFieldsDiffering"]
        rows.append(_row("decrypted header fields", not hdr, f"{len(hdr)} differing" + (f": {hdr}" if hdr else "")))
        pp = plain["plainPages"]
        rows.append(_row("decrypted pages differing", pp["pagesDiffering"] == 0 if not expect_edit else None,
                         f"{pp['pagesDiffering']} pages / {pp['bytesDiffering']} bytes"))
        r = plain["rows"]
        rows.append(_row("schema objects (sqlite_master incl. indexes/triggers)", r["schemaObjectsDiffering"] == 0,
                         f"{r['schemaObjectsDiffering']} of {r['schemaObjectsA']} differing"))
        if expect_edit:
            ex = section["expectations"]
            rows.append(_row("tables differing", ex["onlyTargetTableDiffers"], f"{ex['tablesDifferingCount']} (target only)"))
            changed = sum(len(v.get("changed", [])) + v.get("added", 0) + v.get("removed", 0)
                          for v in r["tablesDiffering"].values())
            rows.append(_row("rows differing", ex["onlyTargetRowDiffers"],
                             f"{changed} (target only) of {r['rowsCompared']} rows compared"))
            rows.append(_row("target row columns differing", ex["targetColumnsDiffering"] == ["message_content"],
                             ",".join(ex["targetColumnsDiffering"])))
            rows.append(_row("pure-Python reader sees the new text", ex["pythonReadsNewValue"], ""))
        else:
            rows.append(_row("rows differing", not r["tablesDiffering"],
                             f"{len(r['tablesDiffering'])} tables differ, {r['rowsCompared']} rows compared"))
        seq_differs = "sqlite_sequence" in r["tablesDiffering"]
        rows.append(_row("sqlite_sequence identical", not seq_differs, ""))
        wcdb = [t for t in r["tablesDiffering"] if t.lower().startswith("wcdb")]
        rows.append(_row("WCDB bookkeeping tables identical", not wcdb,
                         ",".join(report.get("baseline", {}).get("wcdbTables", [])) or "none present"))
        pc = plain["plainChecks"]
        rows.append(_row("PRAGMA integrity_check (plain copy)", pc.get("integrityCheckOk"),
                         pc.get("integrityCheckError", f"{pc.get('integrityCheckRows')} problem rows")))
        rows.append(_row("PRAGMA foreign_key_check (plain copy)", pc.get("foreignKeyCheckRows") == 0,
                         f"{pc.get('foreignKeyCheckRows')} rows"))
        if key == "edit":
            rows.insert(0, _row("UPDATE changed exactly one row", section["rowsChangedByUpdate"] == 1,
                                f"changes()={section['rowsChangedByUpdate']}; journal_mode={section['journalMode']}"))
            ec = section["engineChecksAfter"]
        elif key == "editWal":
            ec = section["engineChecksAfterRecovery"]
            rec = section["afterRecovery"]
            rows.append(_row("after engine recovery: only target row differs",
                             rec["expectations"]["onlyTargetRowDiffers"]
                             and rec["expectations"]["targetColumnsDiffering"] == ["message_content"],
                             f"-wal {rec['fileEffects']['wal']['outcome']}, -shm {rec['fileEffects']['shm']['outcome']}"))
        else:
            ec = None
        if ec:
            rows.append(_row("cipher_integrity_check (engine, after)", ec["cipherIntegrityCheckRows"] == 0,
                             f"{ec['cipherIntegrityCheckRows']} rows"))
            rows.append(_row("PRAGMA integrity_check (engine, encrypted)", ec["integrityCheckOk"], ""))
            rows.append(_row("PRAGMA foreign_key_check (engine)", ec["foreignKeyCheckRows"] == 0,
                             f"{ec['foreignKeyCheckRows']} rows"))
            rows.append(_row("engine reads the new text", ec.get("engineReadsNewValue"), ""))
        tables[title] = rows
    return tables


def print_summary(report: dict[str, Any]) -> None:
    meta = report.get("meta", {})
    print(f"\nlocal write-back experiment: mode={meta.get('mode')} db={meta.get('database')} engine={meta.get('engine')}")
    base = report.get("baseline")
    if base:
        print(f"baseline: keyMode={base['keyMode']} pages={base['pageCount']} walCommittedFrames={base['walCommittedFrames']} "
              f"tables={base['tables']} (chat {base['chatTables']}) indexes={base['indexes']} triggers={base['triggers']} "
              f"rows={base['rows']} target={base['target']['tableLabel']}:{base['target']['localId']}")
    for title, rows in summary_rows(report).items():
        print(f"\n## {title}")
        width = max(len(r[0]) for r in rows)
        for check, verdict, detail in rows:
            print(f"  {check.ljust(width)}  {verdict:4}  {detail}")
    if "error" in report:
        print("\nERROR:", report["error"])
    print("\ncleanup:", report.get("cleanup"))
