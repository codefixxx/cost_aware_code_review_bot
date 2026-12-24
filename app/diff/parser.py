import hashlib
import re
from pathlib import PurePosixPath

from pydantic import BaseModel, Field

from app.domain.models import ChangedFile, FileChangeType, PullRequestDiff

_DIFF_HEADER_RE = re.compile(r"^diff --git a/(.+?) b/(.+?)$")
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

_FILTERED_FILENAMES = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "poetry.lock",
        "Pipfile.lock",
        "Cargo.lock",
        "go.sum",
    }
)
_FILTERED_SUFFIXES = (".min.js", ".min.css", ".pb.go", ".lock", ".map")
_FILTERED_DIR_PARTS = frozenset(
    {"node_modules", "dist", "build", ".next", "target", "__pycache__", ".venv", "vendor"}
)


class DiffLimits(BaseModel):
    """Configurable size limits for diff preprocessing."""

    max_file_lines: int = Field(default=500, gt=0)
    max_pr_diff_lines: int = Field(default=1500, gt=0)
    max_pr_files: int = Field(default=25, gt=0)


class PreparedDiff(BaseModel):
    """Preprocessed diff ready for routing and LLM review."""

    included_files: list[ChangedFile]
    skipped_files: dict[str, str] = Field(default_factory=dict)
    is_partial: bool = False
    total_included_lines: int = 0


def is_filtered_path(path: str) -> bool:
    """Return True if path is a lockfile, minified asset, or generated/vendor file."""
    posix = PurePosixPath(path.replace("\\", "/"))
    if posix.name in _FILTERED_FILENAMES:
        return True
    if any(part in _FILTERED_DIR_PARTS for part in posix.parts):
        return True
    lower_name = posix.name.lower()
    return any(lower_name.endswith(suffix) for suffix in _FILTERED_SUFFIXES)


def compute_patch_hash(path: str, patch: str | None) -> str | None:
    """Compute a deterministic SHA-256 digest for normalized file path and patch."""
    if patch is None:
        return None
    normalized_path = path.replace("\\", "/").strip()
    canonical_patch = "\n".join(line.rstrip() for line in patch.splitlines())
    payload = f"{normalized_path}\n{canonical_patch}".encode()
    return hashlib.sha256(payload).hexdigest()


def parse_patch_lines(patch: str) -> tuple[int, int, set[int], set[int], set[int]]:
    """Extract additions, deletions, added lines, hunk lines, and deleted old-file lines."""
    additions = 0
    deletions = 0
    changed_lines: set[int] = set()
    hunk_lines: set[int] = set()
    deleted_lines: set[int] = set()
    old_line = 0
    new_line = 0
    in_hunk = False

    for line in patch.splitlines():
        hunk_match = _HUNK_HEADER_RE.match(line)
        if hunk_match:
            old_line = int(hunk_match.group(1))
            new_line = int(hunk_match.group(3))
            in_hunk = True
            continue

        if not in_hunk:
            continue

        if line.startswith("+") and not line.startswith("+++"):
            additions += 1
            changed_lines.add(new_line)
            hunk_lines.add(new_line)
            new_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            deletions += 1
            deleted_lines.add(old_line)
            old_line += 1
        elif line.startswith(" "):
            hunk_lines.add(new_line)
            old_line += 1
            new_line += 1
        elif line.startswith("\\ No newline at end of file"):
            continue

    return additions, deletions, changed_lines, hunk_lines, deleted_lines


def _split_git_diff_blocks(diff_text: str) -> list[list[str]]:
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            if current:
                blocks.append(current)
            current = [line]
        elif current:
            current.append(line)
    if current:
        blocks.append(current)
    return blocks


def _parse_single_diff_block(lines: list[str]) -> ChangedFile:
    header_match = _DIFF_HEADER_RE.match(lines[0])
    if not header_match:
        raise ValueError(f"Invalid diff header: {lines[0]}")

    old_path, new_path = header_match.group(1), header_match.group(2)
    previous_path: str | None = None
    change_type = FileChangeType.MODIFIED
    is_binary = False

    hunk_lines: list[str] = []
    in_hunks = False

    for line in lines[1:]:
        if line.startswith("@@ "):
            in_hunks = True
        if in_hunks:
            hunk_lines.append(line)
            continue

        if line.startswith("new file mode "):
            change_type = FileChangeType.ADDED
        elif line.startswith("deleted file mode "):
            change_type = FileChangeType.DELETED
        elif line.startswith("rename from "):
            change_type = FileChangeType.RENAMED
            previous_path = line.removeprefix("rename from ").strip()
        elif line.startswith("rename to "):
            change_type = FileChangeType.RENAMED
            new_path = line.removeprefix("rename to ").strip()
        elif line.startswith("Binary files ") or line == "GIT binary patch":
            is_binary = True

    if previous_path is None and change_type == FileChangeType.RENAMED:
        previous_path = old_path

    patch = "\n".join(hunk_lines) if hunk_lines else None
    additions, deletions, changed_lines, visible_hunk_lines, deleted_lines = (
        parse_patch_lines(patch)
        if (patch is not None and not is_binary)
        else (0, 0, set(), set(), set())
    )

    if change_type == FileChangeType.DELETED:
        changed_lines = set()
        visible_hunk_lines = set()

    filtered = is_filtered_path(new_path)
    skip_reason: str | None = None
    if is_binary:
        skip_reason = "binary_file"
    elif change_type == FileChangeType.DELETED:
        skip_reason = "deleted_file"
    elif filtered:
        skip_reason = "filtered_generated_or_lockfile"
    elif patch is None:
        skip_reason = "missing_patch"

    return ChangedFile(
        path=new_path,
        previous_path=previous_path,
        change_type=change_type,
        additions=additions,
        deletions=deletions,
        patch=patch,
        changed_lines=changed_lines,
        hunk_lines=visible_hunk_lines,
        deleted_lines=deleted_lines,
        content_hash=compute_patch_hash(new_path, patch),
        is_binary=is_binary,
        is_filtered=filtered,
        skip_reason=skip_reason,
    )


def parse_unified_diff(
    diff_text: str,
    *,
    repository: str,
    pr_number: int | None = None,
    base_sha: str | None = None,
    head_sha: str | None = None,
    title: str | None = None,
    description: str | None = None,
) -> PullRequestDiff:
    """Parse raw unified diff text into a normalized PullRequestDiff."""
    if not diff_text.strip():
        raise ValueError("Cannot parse empty diff text.")

    blocks = _split_git_diff_blocks(diff_text)
    if not blocks:
        raise ValueError("No valid 'diff --git' file blocks found in diff text.")

    files = [_parse_single_diff_block(block) for block in blocks]
    return PullRequestDiff(
        repository=repository,
        pr_number=pr_number,
        base_sha=base_sha,
        head_sha=head_sha,
        title=title,
        description=description,
        files=files,
        additions=sum(f.additions for f in files),
        deletions=sum(f.deletions for f in files),
        files_changed=len(files),
    )


def prepare_diff_for_review(
    pr_diff: PullRequestDiff,
    *,
    limits: DiffLimits | None = None,
) -> PreparedDiff:
    """Filter non-reviewable files and enforce size limits without silent truncation."""
    active_limits = limits or DiffLimits()
    included: list[ChangedFile] = []
    skipped: dict[str, str] = {}
    is_partial = False
    running_lines = 0

    for file in pr_diff.files:
        if file.skip_reason is not None:
            skipped[file.path] = file.skip_reason
            continue

        file_changed_lines = file.additions + file.deletions
        if file_changed_lines > active_limits.max_file_lines:
            skipped[file.path] = "oversized_file"
            is_partial = True
            continue

        if len(included) >= active_limits.max_pr_files:
            skipped[file.path] = "pr_file_limit_exceeded"
            is_partial = True
            continue

        if running_lines + file_changed_lines > active_limits.max_pr_diff_lines:
            skipped[file.path] = "pr_diff_limit_exceeded"
            is_partial = True
            continue

        included.append(file)
        running_lines += file_changed_lines

    return PreparedDiff(
        included_files=included,
        skipped_files=skipped,
        is_partial=is_partial,
        total_included_lines=running_lines,
    )
