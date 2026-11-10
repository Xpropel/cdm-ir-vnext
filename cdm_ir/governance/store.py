import json
from pathlib import Path

from cdm_ir.kernel.commit import CommitAuthority, CommitBundle
from cdm_ir.kernel.contracts import deserialize_record
from cdm_ir.kernel.store import AppendOnlyJsonlStore

from .models import Decision, Issue


class GovernanceStore(AppendOnlyJsonlStore):
    allowed_origins = frozenset(("code", "llm", "human", "commit"))
    allowed_model_types = (Issue, Decision)

    def __init__(
        self,
        path,
        *,
        trusted_authority: CommitAuthority | None = None,
        bundle_root=None,
    ) -> None:
        super().__init__(path)
        self.trusted_authority = trusted_authority
        self.bundle_root = (
            Path(bundle_root).expanduser().resolve()
            if bundle_root is not None
            else Path(path).expanduser().resolve().parent / ".cdm-ir-commit-bundles"
        )
        self._bundle_decisions_cache: tuple[tuple[int, int], tuple[Decision, ...]] | None = None

    def _validate_policy(self, record):
        super()._validate_policy(record)
        if record.get("record_type") == "Decision" and record.get("commit_receipt_ref"):
            raise PermissionError("receipt-bound Decisions are visible only through CommitBundle")

    def iter_records(self):
        yield from super().iter_records()
        if self.trusted_authority is None:
            return
        complete = self.bundle_root / "complete"
        if not complete.is_dir():
            return
        yield from self._bundle_decisions(complete)

    def _bundle_decisions(self, complete: Path) -> tuple[Decision, ...]:
        """Receipt-bound Decisions, verified once per completed-bundle state.

        Every canonical view rebuild reads governance records; re-parsing and
        re-verifying thousands of bundle files per read made those views take
        minutes. Bundles land in ``complete`` via rename, which bumps the
        directory mtime, so (dir mtime_ns, bundle count) keys the snapshot.
        """
        paths = sorted(complete.glob("*.json"))
        signature = (complete.stat().st_mtime_ns, len(paths))
        cached = self._bundle_decisions_cache
        if cached is not None and cached[0] == signature:
            return cached[1]
        decisions = []
        for path in paths:
            bundle = CommitBundle.from_dict(json.loads(path.read_text(encoding="utf-8")))
            self.trusted_authority.verify_bundle(bundle)
            decision = deserialize_record(bundle.decision)
            if type(decision) is not Decision:
                raise TypeError("completed CommitBundle does not contain a Decision")
            decisions.append(decision)
        result = tuple(decisions)
        # A publish racing this scan would pair a stale signature with newer
        # bundles; only install the snapshot when the directory did not move.
        if complete.stat().st_mtime_ns == signature[0]:
            self._bundle_decisions_cache = (signature, result)
        return result

    def version(self):
        """Change token covering the jsonl stream and the completed bundles."""
        base = super().version()
        if self.trusted_authority is None:
            return (base, None)
        complete = self.bundle_root / "complete"
        try:
            stat = complete.stat()
        except OSError:
            return (base, None)
        return (base, stat.st_mtime_ns)
