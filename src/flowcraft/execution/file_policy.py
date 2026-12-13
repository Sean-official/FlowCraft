"""Prepared file-copy actions with fixed resources and effects."""
import hashlib
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict


WORKSPACE_TRASH = '.flowcraft-trash'


class Denied(RuntimeError):
    pass


class Conflict(RuntimeError):
    pass


class ApprovalRequired(RuntimeError):
    pass


class DesktopStopped(RuntimeError):
    """Operator stopped desktop input; effects must be checked before any retry."""


class ReplayBlocked(RuntimeError):
    pass


class Unsupported(RuntimeError):
    """Preflight only: the backend has performed no external action."""


def fingerprint(path: Path) -> str:
    if not path.exists():
        return "missing"
    if not path.is_file():
        raise Denied("Resource is not a regular file")
    return hashlib.sha256(path.read_bytes()).hexdigest()


class CopyProposal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    run_id: str
    action_id: str
    capability: str = "file.copy"
    source: str
    target: str
    source_hash: str
    target_hash: str

    @property
    def digest(self):
        return hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode()).hexdigest()


class FilePolicy:
    def __init__(self, root: Path, max_bytes=4*1024*1024, *, publication_tools=()):
        self.root = root.resolve(strict=True)
        self.max_bytes = max_bytes
        self.publication_tools = frozenset(publication_tools)

    def scoped(self, resource: str | Path) -> Path:
        path = Path(resource)
        if not path.is_absolute():
            path = self.root / path
        if any(":" in part for part in path.parts[1:]):
            raise Denied("Alternate data streams are not permitted")
        if path.is_relative_to(self.root) and any(part.casefold() == WORKSPACE_TRASH
                                                  for part in path.relative_to(self.root).parts):
            raise Denied('Workspace recovery resources are not permitted')
        path = path.resolve()
        if path == self.root or not path.is_relative_to(self.root):
            raise Denied("Resource is outside the authorized test directory")
        if any(part.lower().startswith('.env') or part.lower() in {'.git','.aws','.ssh','.codex','.runtime','.agents','.benchmark-initial.json',WORKSPACE_TRASH}
               for part in path.relative_to(self.root).parts):
            raise Denied('Secret and credential resources are not exposed capabilities')
        return path

    def bound(self, resource: str | Path) -> Path:
        """Revalidate an already resolved workspace path."""
        path = self.scoped(resource)
        if path != Path(resource):
            raise Conflict('A previously verified file path changed')
        return path

    def prepare(self, run_id: str, action_id: str, source: str | Path, target: str | Path, *, capability='file.copy'):
        source, target = self.scoped(source), self.scoped(target)
        if source == target or not source.is_file() or source.stat().st_size > self.max_bytes:
            raise Denied("Source is missing, too large, or equal to the target")
        if not target.parent.is_dir():
            raise Denied("Target directory must already exist")
        return CopyProposal(run_id=run_id, action_id=action_id, capability=capability, source=str(source), target=str(target),
                            source_hash=fingerprint(source), target_hash=fingerprint(target))

    def validate(self, proposal: CopyProposal):
        self.check_scope(proposal)
        current = self.prepare(proposal.run_id, proposal.action_id, proposal.source, proposal.target,capability=proposal.capability)
        if current != proposal:
            raise Conflict("Resource changed after the action was prepared")

    def check_scope(self, proposal: CopyProposal):
        from flowcraft.execution.inspection_commands import INSPECTION_COMMANDS
        if proposal.capability not in self.publication_tools and proposal.capability not in INSPECTION_COMMANDS and proposal.capability not in {'file.copy','fs.list','text.index','text.write','text.edit','text.summarize','app.save_text','archive.create',
                                       'artifact.read_slice','text.search','text.edit_preview','file.move','media.clip_video','media.extract_frame','media.transcribe',
                                       'image.crop', 'image.resize', 'image.convert', 'file.collect', 'archive.pack', 'archive.inspect',
                                       'archive.list', 'archive.extract',
                                       'browser.browse','browser.interact','browser.collect','browser.collect_pages',
                                       'web.search','web.download',
                                       'sandbox.compute',
                                       'excel.summarize','excel.orders_summary','excel.export_csv',
                                       'excel.combine','excel.analyze','word.compose','word.report','word.export_pdf',
                                       'document.extract_text','document.extract_structure',
                                       'data.transform','data.export_csv','data.export_xlsx',
                                       'data.join','data.query','pdf.render_page','ocr.read',
                                       'xlsx.read_range','xlsx.update_cells','docx.update_text',
                                       'app.background_artifact'}:
            raise Denied("Capability is not registered")
        self.scoped(proposal.source)
        self.scoped(proposal.target)
