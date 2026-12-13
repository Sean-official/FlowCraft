"""One guarded publication contract for background file and application backends."""
import os
from pathlib import Path
import shutil
import time
import uuid

from flowcraft.execution.file_policy import Conflict, CopyProposal, FilePolicy, ReplayBlocked, Unsupported, fingerprint
from flowcraft.execution.action_ledger import Ledger


class ApiCopyBackend:
    name = "api"

    def __init__(self, supported=True):
        self.supported = supported

    def preflight(self):
        if not self.supported:
            raise Unsupported("Copy API unavailable in this test case")

    def stage_copy(self, source, staged, timeout_s):
        shutil.copyfile(source, staged)
        with staged.open("rb+") as file:
            os.fsync(file.fileno())
        return {"commands": ["shutil.copyfile"]}


class GuardedCopyExecutor:
    def __init__(self, policy: FilePolicy, ledger: Ledger, backend=None, check=None):
        self.policy, self.ledger = policy, ledger
        self.backend = backend or ApiCopyBackend()
        self.check = check or (lambda:None)

    def execute(self, p: CopyProposal, *, approval_id=None, timeout_s=20):
        if not 0 < timeout_s <= 120:
            raise ValueError("Action timeout must be between 0 and 120 seconds")
        self.check()
        self.policy.check_scope(p)
        self.ledger.prepare(p)
        previous = self.ledger.state(p)
        if previous["state"] == "VERIFIED":
            if fingerprint(self.policy.scoped(p.target)) != p.source_hash:
                raise Conflict("Verified output changed; cached success cannot be reused")
            import json
            return json.loads(previous["result"])
        if previous["state"] != "PREPARED":
            raise ReplayBlocked("Unconfirmed write intent must be reconciled before execution")
        self.policy.validate(p)
        backend = self.backend
        backend.preflight()
        if hasattr(backend, 'bind_proposal'):
            backend.bind_proposal(p)
        cached = self.ledger.claim(p, backend.name, approval_id)
        if cached is not None:
            if fingerprint(self.policy.scoped(p.target)) != p.source_hash:
                raise Conflict("Verified output changed during concurrent execution")
            return cached
        started = time.monotonic()
        source, target = Path(p.source), Path(p.target)
        staged = target.parent / (".flowcraft-" + str(uuid.uuid4()) + ".tmp")
        outcome = 'failed'
        try:
            self.check()
            details = backend.stage_copy(source, staged, timeout_s)
            if time.monotonic() - started >= timeout_s:
                raise TimeoutError("Deadline exceeded before publication")
            self.policy.validate(p)
            self.check()
            if fingerprint(staged) != p.source_hash:
                raise Conflict("Staged result does not match the prepared input")
            if hasattr(backend, 'check_desktop'):
                backend.check_desktop()
            if p.target_hash == "missing":
                if os.name == "nt":
                    os.rename(staged, target)  # Windows rename refuses an existing target.
                else:
                    os.link(staged, target)  # Atomic no-clobber publication on POSIX.
            else:
                os.replace(staged, target)
            if fingerprint(target) != p.source_hash:
                raise Conflict("Published result failed verification")
            result = {"backend": backend.name, "target": str(target), "sha256": p.source_hash, **details}
            self.ledger.finish(p, "VERIFIED", result)
            outcome = 'completed'
            return result
        except Exception as error:
            from flowcraft.execution.file_policy import DesktopStopped
            from flowcraft.execution.control import RunCancelled
            if isinstance(error, (DesktopStopped,RunCancelled)):
                outcome = 'stopped'
            self.ledger.finish(p, "UNKNOWN", {"error_type": type(error).__name__})
            raise
        finally:
            if staged.exists():
                staged.unlink()
            if hasattr(backend, 'finish_desktop'):
                backend.finish_desktop(outcome)
