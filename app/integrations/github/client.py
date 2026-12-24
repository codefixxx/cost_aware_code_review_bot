import re
from typing import Any, Protocol

import httpx

from app.diff.parser import compute_patch_hash, is_filtered_path, parse_patch_lines
from app.domain.models import ChangedFile, FileChangeType, PullRequestDiff

_NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')

_GITHUB_STATUS_MAP: dict[str, FileChangeType] = {
    "added": FileChangeType.ADDED,
    "modified": FileChangeType.MODIFIED,
    "removed": FileChangeType.DELETED,
    "renamed": FileChangeType.RENAMED,
}


class GitHubAPIError(Exception):
    """Base error for GitHub REST API failures."""


class GitHubRateLimitError(GitHubAPIError):
    """Raised when GitHub API rate limit is hit."""

    def __init__(self, message: str, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class GitHubClientProtocol(Protocol):
    """Abstraction over GitHub PR retrieval and review publication."""

    async def fetch_pull_request_diff(
        self,
        *,
        repository: str,
        pr_number: int,
    ) -> PullRequestDiff:
        ...

    async def list_pull_request_reviews(
        self,
        *,
        repository: str,
        pr_number: int,
    ) -> list[dict[str, Any]]:
        ...

    async def submit_pull_request_review(
        self,
        *,
        repository: str,
        pr_number: int,
        commit_sha: str,
        body: str,
        comments: list[dict[str, Any]],
    ) -> dict[str, Any]:
        ...


class MockGitHubClient:
    """Deterministic in-memory GitHub client for TEST mode."""

    def __init__(
        self,
        *,
        pr_diff: PullRequestDiff | None = None,
        timeout_after_accepting: bool = False,
        raise_error: GitHubAPIError | None = None,
    ) -> None:
        self._pr_diff = pr_diff
        self._timeout_after_accepting = timeout_after_accepting
        self._raise_error = raise_error
        self.submitted_reviews: list[dict[str, Any]] = []

    async def fetch_pull_request_diff(
        self,
        *,
        repository: str,
        pr_number: int,
    ) -> PullRequestDiff:
        if self._pr_diff is not None:
            return self._pr_diff
        return PullRequestDiff(
            repository=repository,
            pr_number=pr_number,
            base_sha="mock_base",
            head_sha="mock_head",
            files=[],
            additions=0,
            deletions=0,
            files_changed=0,
        )

    async def list_pull_request_reviews(
        self,
        *,
        repository: str,
        pr_number: int,
    ) -> list[dict[str, Any]]:
        return list(self.submitted_reviews)

    async def submit_pull_request_review(
        self,
        *,
        repository: str,
        pr_number: int,
        commit_sha: str,
        body: str,
        comments: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if self._raise_error is not None:
            raise self._raise_error
        review_record: dict[str, Any] = {
            "id": len(self.submitted_reviews) + 1,
            "html_url": f"https://github.com/{repository}/pull/{pr_number}#pullrequestreview-1",
            "commit_id": commit_sha,
            "body": body,
            "comments": comments,
        }
        self.submitted_reviews.append(review_record)
        if self._timeout_after_accepting:
            raise httpx.ReadTimeout("Simulated timeout after GitHub accepted review")
        return review_record


def _parse_retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None


def _raise_for_github_error(response: httpx.Response) -> None:
    if response.status_code < 400:
        return
    retry_after = _parse_retry_after(response.headers)
    is_rate_limit = response.status_code == 429 or (
        response.status_code == 403 and response.headers.get("x-ratelimit-remaining") == "0"
    )
    if is_rate_limit:
        raise GitHubRateLimitError(
            f"GitHub rate limit hit ({response.status_code})",
            retry_after_seconds=retry_after,
        )
    raise GitHubAPIError(f"GitHub API error {response.status_code}: {response.text}")


def _normalize_github_file(raw_file: dict[str, Any]) -> ChangedFile:
    path = str(raw_file["filename"])
    previous_path = raw_file.get("previous_filename")
    status_str = str(raw_file.get("status", "modified")).lower()
    change_type = _GITHUB_STATUS_MAP.get(status_str, FileChangeType.MODIFIED)
    patch = raw_file.get("patch")
    patch_str = str(patch) if isinstance(patch, str) else None

    if patch_str is not None:
        additions, deletions, changed_lines, hunk_lines, deleted_lines = parse_patch_lines(
            patch_str
        )
    else:
        additions = int(raw_file.get("additions", 0))
        deletions = int(raw_file.get("deletions", 0))
        changed_lines, hunk_lines, deleted_lines = set(), set(), set()

    if change_type == FileChangeType.DELETED:
        changed_lines = set()
        hunk_lines = set()

    filtered = is_filtered_path(path)
    is_binary = patch_str is None and additions == 0 and deletions == 0 and change_type != (
        FileChangeType.DELETED
    )

    skip_reason: str | None = None
    if is_binary:
        skip_reason = "binary_file"
    elif change_type == FileChangeType.DELETED:
        skip_reason = "deleted_file"
    elif filtered:
        skip_reason = "filtered_generated_or_lockfile"
    elif patch_str is None:
        skip_reason = "missing_patch"

    return ChangedFile(
        path=path,
        previous_path=str(previous_path) if previous_path else None,
        change_type=change_type,
        additions=additions,
        deletions=deletions,
        patch=patch_str,
        changed_lines=changed_lines,
        hunk_lines=hunk_lines,
        deleted_lines=deleted_lines,
        content_hash=compute_patch_hash(path, patch_str),
        is_binary=is_binary,
        is_filtered=filtered,
        skip_reason=skip_reason,
    )


class HttpGitHubClient:
    """Async GitHub REST API client supporting PAT or App installation tokens."""

    def __init__(
        self,
        *,
        token: str,
        base_url: str = "https://api.github.com",
        timeout_seconds: float = 15.0,
    ) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    async def fetch_pull_request_diff(
        self,
        *,
        repository: str,
        pr_number: int,
    ) -> PullRequestDiff:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            pr_resp = await client.get(
                f"{self._base_url}/repos/{repository}/pulls/{pr_number}",
                headers=self._headers(),
            )
            _raise_for_github_error(pr_resp)
            pr_data = pr_resp.json()

            raw_files: list[dict[str, Any]] = []
            next_url: str | None = (
                f"{self._base_url}/repos/{repository}/pulls/{pr_number}/files?per_page=100"
            )
            while next_url is not None:
                files_resp = await client.get(next_url, headers=self._headers())
                _raise_for_github_error(files_resp)
                page_items = files_resp.json()
                if isinstance(page_items, list):
                    raw_files.extend(page_items)
                link_header = files_resp.headers.get("link", "")
                match = _NEXT_LINK_RE.search(link_header)
                next_url = match.group(1) if match else None

        files = [_normalize_github_file(item) for item in raw_files]
        base = pr_data.get("base") or {}
        head = pr_data.get("head") or {}
        return PullRequestDiff(
            repository=repository,
            pr_number=pr_number,
            base_sha=base.get("sha"),
            head_sha=head.get("sha"),
            title=pr_data.get("title"),
            description=pr_data.get("body"),
            files=files,
            additions=sum(f.additions for f in files),
            deletions=sum(f.deletions for f in files),
            files_changed=len(files),
        )

    async def list_pull_request_reviews(
        self,
        *,
        repository: str,
        pr_number: int,
    ) -> list[dict[str, Any]]:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(
                f"{self._base_url}/repos/{repository}/pulls/{pr_number}/reviews",
                headers=self._headers(),
            )
            _raise_for_github_error(resp)
            data = resp.json()
            return data if isinstance(data, list) else []

    async def submit_pull_request_review(
        self,
        *,
        repository: str,
        pr_number: int,
        commit_sha: str,
        body: str,
        comments: list[dict[str, Any]],
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "commit_id": commit_sha,
            "body": body,
            "event": "COMMENT",
            "comments": comments,
        }
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{self._base_url}/repos/{repository}/pulls/{pr_number}/reviews",
                headers=self._headers(),
                json=payload,
            )
            _raise_for_github_error(resp)
            data = resp.json()
            return data if isinstance(data, dict) else {}
