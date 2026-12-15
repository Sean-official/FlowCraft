"""Resolve visible workspace paths and reject links and protected entries."""
from pathlib import Path, PureWindowsPath
import stat

from flowcraft.execution.file_policy import Denied, FilePolicy


WORKFLOW_SUFFIX = ".workflow"
WORKFLOW_SUFFIXES = (WORKFLOW_SUFFIX, ".workflow.json")


def workflow_stem(filename: str) -> str:
    """Strip the complete current or legacy workflow extension exactly once."""
    for suffix in WORKFLOW_SUFFIXES:
        if filename.casefold().endswith(suffix):
            return filename[:-len(suffix)]
    return filename


_SENSITIVE_NAMES = frozenset({
    "secrets", "secret", "credentials", "credential", "credential-store", "keyring", "keystore",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "authorized_keys", "known_hosts",
    "api_key", "api-key", "apikey", "token", "tokens", "password", "passwords",
})
_CONTROL_NAMES = frozenset({"workflows-control", "runs-control", "application-actions"})
_CONTROL_DATABASES = frozenset({"runtime", "actions", "checkpoints", "requests", "publications", "drafts", "goal-steps"})
_CREDENTIAL_SUFFIXES = frozenset({".key", ".pem", ".p12", ".pfx", ".kdbx"})


def _private_name(name: str) -> bool:
    if (not name or name.startswith(".") or name != name.rstrip(" .")
            or any(character in name for character in ":/\\")
            or any(ord(character) < 32 or ord(character) == 127 for character in name)):
        return True
    folded = name.casefold()
    part = Path(folded)
    return (folded in _CONTROL_NAMES or folded in _SENSITIVE_NAMES
            or part.stem in _SENSITIVE_NAMES or part.suffix in _CREDENTIAL_SUFFIXES
            or folded.startswith(("client_secret", "client-secret", "service_account", "service-account", "oauth_credentials"))
            or (part.stem in _CONTROL_DATABASES and part.suffix in {".sqlite", ".sqlite3", ".db"}))


def workspace_path_parts(relative: str) -> tuple[str, ...]:
    if not isinstance(relative, str) or len(relative) > 4096:
        raise Denied("Workspace path must be a bounded relative string")
    if not relative:
        return ()
    normalized = relative.replace("\\", "/")
    if (normalized.startswith("/") or PureWindowsPath(relative).drive or ":" in normalized
            or "\0" in normalized):
        raise Denied("Absolute paths and alternate data streams are not allowed")
    parts = tuple(normalized.rstrip("/").split("/"))
    if any(part in {".", ".."} or _private_name(part) for part in parts):
        raise Denied("Hidden, credential and run-control paths are not browsable")
    return parts


def _is_alias(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def path_metadata(path: Path, *, visible: bool = True, reject_reparse: bool = False):
    if visible and _private_name(path.name):
        raise Denied("Private workspace entry is not browsable")
    info = path.lstat()
    attributes = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or _is_alias(path):
        raise Denied("Symbolic links and junctions are not browsable")
    if reject_reparse and attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise Denied("Workspace entry is a reparse point")
    if visible and attributes & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM):
        raise Denied("Hidden or system entries are not browsable")
    return info


def workspace_metadata_path(policy: FilePolicy, parts: tuple[str, ...], *, reject_reparse: bool = False):
    root = policy.root
    info = path_metadata(root, visible=False, reject_reparse=reject_reparse)
    if root.resolve() != root:
        raise Denied("Workspace root was redirected")
    current = root
    for part in parts:
        current = current / part
        info = path_metadata(current, reject_reparse=reject_reparse)
    if parts:
        # FilePolicy intentionally rejects its root, which is handled only by
        # the explicit empty-relative branch. Every returned child uses scoped.
        scoped = policy.scoped("/".join(parts))
        if scoped != current or current.resolve() != current:
            raise Denied("Workspace entry was redirected")
    return current, info


def workspace_file_path(policy: FilePolicy, parts: tuple[str, ...], *, create: bool = False) -> Path:
    """Scope a visible regular file, or a new name in an existing visible directory."""
    if create:
        parent, info = workspace_metadata_path(policy, parts[:-1])
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError("Workspace file requires a directory")
        path = parent / parts[-1]
        if _is_alias(path) or policy.scoped(path) != path:
            raise Denied("Workspace entry was redirected")
        return path
    path, info = workspace_metadata_path(policy, parts)
    if not stat.S_ISREG(info.st_mode):
        raise Denied("Workspace entry must be a regular file")
    return path
