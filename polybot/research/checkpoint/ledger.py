"""
Idempotent SQLite WAL + JSONL Experiment Checkpointer & Crash Recovery (`ledger.py`).

Supports atomic batched commits, resume skipping already completed configs,
stale `RUNNING` heartbeat reclamation on restart, and safe SQLite `.backup()`
uploads to `s3://<bucket>/research/checkpoints/<run_id>/`.
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import json
import sqlite3
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from polybot.research.composer import ResearchConfiguration


def _utc_now_iso() -> str:
    return datetime.datetime.now(tz=datetime.timezone.utc).isoformat()


def _parse_iso_ts(val: Optional[str]) -> float:
    if not val:
        return 0.0
    try:
        return datetime.datetime.fromisoformat(val).timestamp()
    except ValueError:
        return 0.0


@dataclass(frozen=True)
class ExperimentRecord:
    experiment_id: str
    config_id: str
    model_id: str
    rule_ids: Tuple[str, ...]
    compounding_ids: Tuple[str, ...]
    dataset_manifest_sha256: str
    git_commit_sha: str
    stage: str
    status: str
    validation_status: str
    started_at_utc: Optional[str]
    completed_at_utc: Optional[str]
    heartbeat_utc: Optional[str]


class ExperimentLedger:
    """Crash-recoverable SQLite WAL + JSONL checkpoint store for Kaggle runs."""

    def __init__(
        self,
        ledger_dir: Path,
        run_id: str,
        dataset_manifest_sha256: str,
        git_commit_sha: str = "unknown",
        flush_every: int = 25,
    ):
        self.ledger_dir = Path(ledger_dir)
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.ledger_dir / "experiment_ledger.db"
        self.jsonl_path = self.ledger_dir / "results.jsonl"
        self.run_id = run_id
        self.dataset_manifest_sha256 = dataset_manifest_sha256
        self.git_commit_sha = git_commit_sha
        self.flush_every = max(1, int(flush_every))

        self._conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._create_schema()
        self._unflushed_count = 0

    def _create_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS experiments (
                experiment_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                config_id TEXT NOT NULL,
                model_id TEXT NOT NULL,
                rule_ids_json TEXT NOT NULL,
                compounding_ids_json TEXT NOT NULL,
                dataset_manifest_sha256 TEXT NOT NULL,
                git_commit_sha TEXT NOT NULL,
                parameters_json TEXT NOT NULL,
                stage TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at_utc TEXT,
                completed_at_utc TEXT,
                heartbeat_utc TEXT,
                dev_metrics_json TEXT,
                oos_metrics_json TEXT,
                mc_metrics_json TEXT,
                validation_status TEXT NOT NULL,
                UNIQUE(config_id, dataset_manifest_sha256, git_commit_sha, stage)
            )
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self.flush()
        self._conn.close()

    def flush(self) -> None:
        self._conn.commit()
        self._unflushed_count = 0

    def _maybe_commit(self, force: bool = False) -> None:
        self._unflushed_count += 1
        if force or self._unflushed_count >= self.flush_every:
            self.flush()

    def register_experiment(
        self,
        config: ResearchConfiguration,
        stage: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Idempotently enqueue an experiment returning existing or newly created experiment_id."""
        row = self._conn.execute(
            """
            SELECT experiment_id FROM experiments
            WHERE config_id = ? AND dataset_manifest_sha256 = ? AND git_commit_sha = ? AND stage = ?
            """,
            (config.config_id, self.dataset_manifest_sha256, self.git_commit_sha, stage),
        ).fetchone()
        if row:
            return str(row["experiment_id"])

        exp_id = f"{self.run_id}:{stage}:{config.config_id}:{uuid.uuid4().hex[:8]}"
        params_payload = json.dumps(parameters or config.to_strategy_overrides(), sort_keys=True)
        self._conn.execute(
            """
            INSERT INTO experiments (
                experiment_id, run_id, config_id, model_id, rule_ids_json, compounding_ids_json,
                dataset_manifest_sha256, git_commit_sha, parameters_json, stage, status, validation_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', 'UNVERIFIED')
            """,
            (
                exp_id,
                self.run_id,
                config.config_id,
                config.model.model_id,
                json.dumps([r.rule_id for r in config.rules]),
                json.dumps([c.compounding_id for c in config.compounding]),
                self.dataset_manifest_sha256,
                self.git_commit_sha,
                params_payload,
                stage,
            ),
        )
        self._conn.commit()
        return exp_id

    def completed_keys(self, stage: Optional[str] = None) -> Set[Tuple[str, str]]:
        """Return `(config_id, stage)` pairs already finished (`COMPLETED` or `REJECTED_GATE`)."""
        query = """
            SELECT config_id, stage FROM experiments
            WHERE dataset_manifest_sha256 = ? AND git_commit_sha = ?
              AND status IN ('COMPLETED', 'REJECTED_GATE')
        """
        args: List[Any] = [self.dataset_manifest_sha256, self.git_commit_sha]
        if stage is not None:
            query += " AND stage = ?"
            args.append(stage)
        rows = self._conn.execute(query, tuple(args)).fetchall()
        return {(str(r["config_id"]), str(r["stage"])) for r in rows}

    def recover_stale_runs(self, stale_after_sec: float = 900.0, now_utc_ts: Optional[float] = None) -> int:
        """Reset `RUNNING` experiments whose heartbeat timed out back to `PENDING` on resume."""
        now_ts = now_utc_ts if now_utc_ts is not None else datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
        rows = self._conn.execute(
            "SELECT experiment_id, heartbeat_utc, started_at_utc FROM experiments WHERE status = 'RUNNING'"
        ).fetchall()
        recovered = 0
        for r in rows:
            hb_ts = _parse_iso_ts(r["heartbeat_utc"] or r["started_at_utc"])
            if (now_ts - hb_ts) >= stale_after_sec:
                self._conn.execute(
                    "UPDATE experiments SET status = 'PENDING', heartbeat_utc = NULL WHERE experiment_id = ?",
                    (r["experiment_id"],),
                )
                recovered += 1
        if recovered > 0:
            self.flush()
        return recovered

    def mark_running(self, experiment_id: str) -> None:
        now = _utc_now_iso()
        self._conn.execute(
            "UPDATE experiments SET status = 'RUNNING', started_at_utc = ?, heartbeat_utc = ? WHERE experiment_id = ?",
            (now, now, experiment_id),
        )
        self._conn.commit()

    def heartbeat(self, experiment_id: str) -> None:
        self._conn.execute(
            "UPDATE experiments SET heartbeat_utc = ? WHERE experiment_id = ?",
            (_utc_now_iso(), experiment_id),
        )
        self._maybe_commit()

    def record_completion(
        self,
        experiment_id: str,
        dev_metrics: Dict[str, Any],
        oos_metrics: Optional[Dict[str, Any]] = None,
        mc_metrics: Optional[Dict[str, Any]] = None,
        validation_status: str = "VERIFIED",
        final_status: str = "COMPLETED",
        force_flush: bool = False,
    ) -> None:
        now = _utc_now_iso()
        self._conn.execute(
            """
            UPDATE experiments
            SET status = ?, completed_at_utc = ?, heartbeat_utc = ?,
                dev_metrics_json = ?, oos_metrics_json = ?, mc_metrics_json = ?, validation_status = ?
            WHERE experiment_id = ?
            """,
            (
                final_status,
                now,
                now,
                json.dumps(dev_metrics, sort_keys=True),
                json.dumps(oos_metrics or {}, sort_keys=True),
                json.dumps(mc_metrics or {}, sort_keys=True),
                validation_status,
                experiment_id,
            ),
        )
        self._maybe_commit(force=force_flush)

        row = self._conn.execute("SELECT * FROM experiments WHERE experiment_id = ?", (experiment_id,)).fetchone()
        if row:
            with self.jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(dict(row), sort_keys=True) + "\n")

    def mark_failed(self, experiment_id: str, error: str) -> None:
        self.record_completion(
            experiment_id,
            dev_metrics={"error": error},
            validation_status="FAILED",
            final_status="FAILED",
            force_flush=True,
        )

    def fetch_all_records(self, stage: Optional[str] = None, all_runs: bool = False) -> List[Dict[str, Any]]:
        if all_runs:
            q = "SELECT * FROM experiments WHERE 1=1"
            args: List[Any] = []
        else:
            q = "SELECT * FROM experiments WHERE run_id = ?"
            args = [self.run_id]
        if stage is not None:
            q += " AND stage = ?"
            args.append(stage)
        rows = self._conn.execute(q, tuple(args)).fetchall()
        return [dict(r) for r in rows]

    def fetch_dev_metrics_cache(
        self,
        dataset_manifest_sha256: Optional[str] = None,
        stages: Optional[Sequence[str]] = None,
    ) -> Dict[Tuple[str, str], Dict[str, Any]]:
        """
        Return completed `(config_id, stage) -> parsed record` from the ledger database
        across prior restored `run_id` / `git_commit_sha` entries sharing `dataset_manifest_sha256`.
        """
        q = """
            SELECT config_id, model_id, rule_ids_json, compounding_ids_json, stage, dev_metrics_json,
                   dataset_manifest_sha256, completed_at_utc
            FROM experiments
            WHERE status IN ('COMPLETED', 'REJECTED_GATE')
              AND dev_metrics_json IS NOT NULL
              AND dev_metrics_json != ''
        """
        args: List[Any] = []
        if dataset_manifest_sha256:
            q += " AND dataset_manifest_sha256 = ?"
            args.append(dataset_manifest_sha256)
        if stages:
            placeholders = ",".join("?" for _ in stages)
            q += f" AND stage IN ({placeholders})"
            args.extend(stages)
        q += " ORDER BY COALESCE(completed_at_utc, '') ASC"

        out: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for row in self._conn.execute(q, tuple(args)).fetchall():
            try:
                dm = json.loads(row["dev_metrics_json"])
            except Exception:
                continue
            out[(str(row["config_id"]), str(row["stage"]))] = {
                "config_id": str(row["config_id"]),
                "model_id": str(row["model_id"]),
                "rule_ids": json.loads(row["rule_ids_json"]),
                "compounding_ids": json.loads(row["compounding_ids_json"]),
                "stage": str(row["stage"]),
                "dev_metrics": dm,
            }
        return out

    def import_jsonl_fallback(self, jsonl_path: Optional[Path] = None) -> int:
        """Backfill completed rows from `results.jsonl` when SQLite DB is absent or incomplete."""
        src = Path(jsonl_path) if jsonl_path else self.jsonl_path
        if not src.exists():
            return 0
        imported = 0
        for line in src.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            cid = rec.get("config_id")
            if not cid or rec.get("status") not in ("COMPLETED", "REJECTED_GATE"):
                continue
            try:
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO experiments (
                        experiment_id, run_id, config_id, model_id, rule_ids_json, compounding_ids_json,
                        dataset_manifest_sha256, git_commit_sha, parameters_json, stage, status,
                        started_at_utc, completed_at_utc, heartbeat_utc,
                        dev_metrics_json, oos_metrics_json, mc_metrics_json, validation_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(rec.get("experiment_id") or f"{rec.get('run_id', self.run_id)}:{rec.get('stage', 'DEV')}:{cid}"),
                        str(rec.get("run_id") or self.run_id),
                        str(cid),
                        str(rec.get("model_id", "")),
                        str(rec.get("rule_ids_json", "[]")),
                        str(rec.get("compounding_ids_json", "[]")),
                        str(rec.get("dataset_manifest_sha256", self.dataset_manifest_sha256)),
                        str(rec.get("git_commit_sha", "restored")),
                        str(rec.get("parameters_json", "{}")),
                        str(rec.get("stage", "DEV")),
                        str(rec.get("status", "COMPLETED")),
                        rec.get("started_at_utc"),
                        rec.get("completed_at_utc"),
                        rec.get("heartbeat_utc"),
                        rec.get("dev_metrics_json"),
                        rec.get("oos_metrics_json"),
                        rec.get("mc_metrics_json"),
                        str(rec.get("validation_status", "DEV_ONLY")),
                    ),
                )
                imported += 1
            except sqlite3.Error:
                continue
        if imported > 0:
            self._conn.commit()
        return imported

    def merge_from_checkpoint_dir(self, src_dir: Path) -> int:
        """
        Merge completed experiments from another checkpoint directory (`experiment_ledger.db`
        and/or `results.jsonl`) without overwriting newer completed rows.
        """
        src_path = Path(src_dir)
        merged = 0
        existing_exp_ids: Set[str] = {
            str(r["experiment_id"])
            for r in self._conn.execute("SELECT experiment_id FROM experiments").fetchall()
        }
        src_db = src_path / "experiment_ledger.db"
        if src_db.exists():
            src_conn = sqlite3.connect(str(src_db), timeout=30.0)
            src_conn.row_factory = sqlite3.Row
            try:
                rows = src_conn.execute(
                    """
                    SELECT experiment_id, run_id, config_id, model_id, rule_ids_json, compounding_ids_json,
                           dataset_manifest_sha256, git_commit_sha, parameters_json, stage, status,
                           started_at_utc, completed_at_utc, heartbeat_utc,
                           dev_metrics_json, oos_metrics_json, mc_metrics_json, validation_status
                    FROM experiments
                    WHERE status IN ('COMPLETED', 'REJECTED_GATE')
                    """
                ).fetchall()
            finally:
                src_conn.close()

            new_jsonl_lines: List[str] = []
            for r in rows:
                exp_id = str(r["experiment_id"])
                vals = (
                    exp_id,
                    str(r["run_id"]),
                    str(r["config_id"]),
                    str(r["model_id"]),
                    str(r["rule_ids_json"]),
                    str(r["compounding_ids_json"]),
                    str(r["dataset_manifest_sha256"]),
                    str(r["git_commit_sha"]),
                    str(r["parameters_json"]),
                    str(r["stage"]),
                    str(r["status"]),
                    r["started_at_utc"],
                    r["completed_at_utc"],
                    r["heartbeat_utc"],
                    r["dev_metrics_json"],
                    r["oos_metrics_json"],
                    r["mc_metrics_json"],
                    str(r["validation_status"]),
                )
                try:
                    cur = self._conn.execute(
                        """
                        INSERT INTO experiments (
                            experiment_id, run_id, config_id, model_id, rule_ids_json, compounding_ids_json,
                            dataset_manifest_sha256, git_commit_sha, parameters_json, stage, status,
                            started_at_utc, completed_at_utc, heartbeat_utc,
                            dev_metrics_json, oos_metrics_json, mc_metrics_json, validation_status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(config_id, dataset_manifest_sha256, git_commit_sha, stage) DO UPDATE SET
                            status = excluded.status,
                            completed_at_utc = excluded.completed_at_utc,
                            heartbeat_utc = excluded.heartbeat_utc,
                            dev_metrics_json = excluded.dev_metrics_json,
                            oos_metrics_json = excluded.oos_metrics_json,
                            mc_metrics_json = excluded.mc_metrics_json,
                            validation_status = excluded.validation_status
                        WHERE experiments.status NOT IN ('COMPLETED', 'REJECTED_GATE')
                        """,
                        vals,
                    )
                    if cur.rowcount > 0 or exp_id not in existing_exp_ids:
                        merged += 1
                        if exp_id not in existing_exp_ids:
                            existing_exp_ids.add(exp_id)
                            new_jsonl_lines.append(json.dumps(dict(r), sort_keys=True))
                except sqlite3.IntegrityError:
                    continue
            if new_jsonl_lines:
                with self.jsonl_path.open("a", encoding="utf-8") as fh:
                    for line in new_jsonl_lines:
                        fh.write(line + "\n")
            self._conn.commit()

        src_jsonl = src_path / "results.jsonl"
        if src_jsonl.exists():
            merged += self.import_jsonl_fallback(src_jsonl)
        return merged

    @classmethod
    def restore_from_s3(
        cls,
        ledger_dir: Path,
        checkpoint_run_id: str,
        s3_client: Any,
        bucket: str,
        prefix: str = "research/checkpoints",
    ) -> Dict[str, Any]:
        """Download existing `experiment_ledger.db` and `results.jsonl` from S3 checkpoint prefix cleanly."""
        target_dir = Path(ledger_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        clean_prefix = prefix.strip("/")
        downloaded: List[str] = []
        missing: List[str] = []

        for name in ("experiment_ledger.db", "results.jsonl"):
            s3_key = f"{clean_prefix}/{checkpoint_run_id}/{name}"
            dest = target_dir / name
            try:
                resp = s3_client.get_object(Bucket=bucket, Key=s3_key)
                body = resp["Body"]
                raw = body if isinstance(body, (bytes, bytearray)) else body.read()
                tmp_dest = target_dir / f"{name}.tmp"
                tmp_dest.write_bytes(raw)
                tmp_dest.replace(dest)
                downloaded.append(s3_key)
            except Exception:
                missing.append(s3_key)

        return {
            "checkpoint_run_id": checkpoint_run_id,
            "ledger_dir": str(target_dir),
            "downloaded": downloaded,
            "missing": missing,
            "restored": len(downloaded) > 0,
        }

    def sync_to_s3(
        self,
        s3_client: Any,
        bucket: str,
        prefix: str = "research/checkpoints",
        remote_run_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Safely back up WAL-consistent SQLite `.backup` + `results.jsonl` to S3."""
        self.flush()
        clean_prefix = prefix.strip("/")
        target_run_id = remote_run_id or self.run_id
        uploaded: List[str] = []

        with tempfile.TemporaryDirectory(prefix="polybot_ckpt_") as td:
            backup_db = Path(td) / "experiment_ledger.db"
            dst_conn = sqlite3.connect(str(backup_db))
            try:
                self._conn.backup(dst_conn)
            finally:
                dst_conn.close()

            for local_p, name in ((backup_db, "experiment_ledger.db"), (self.jsonl_path, "results.jsonl")):
                if not local_p.exists():
                    continue
                data = local_p.read_bytes()
                md5_b64 = base64.b64encode(hashlib.md5(data).digest()).decode("ascii")
                s3_key = f"{clean_prefix}/{target_run_id}/{name}"
                s3_client.put_object(Bucket=bucket, Key=s3_key, Body=data, ContentMD5=md5_b64)
                uploaded.append(s3_key)

        return {"run_id": target_run_id, "uploaded": uploaded}
