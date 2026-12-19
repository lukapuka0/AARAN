"""Offline-first, permission-checked public research seam.

This module has no network client. A backend must be injected by a later,
separately reviewed integration.
"""

from dataclasses import dataclass
from typing import Protocol


class ResearchPermissionDenied(PermissionError):
    def __init__(self, operation, target, access_log=()):
        self.operation = operation
        self.target = target
        self.access_log = tuple(dict(item) for item in access_log)
        super().__init__(f"Permission denied for research {operation}.")


class ResearchBackendError(RuntimeError):
    def __init__(self, operation, access_log):
        self.operation = operation
        self.access_log = tuple(dict(item) for item in access_log)
        super().__init__(f"Research backend {operation} failed.")


@dataclass(frozen=True)
class PublicSource:
    source_id: str
    url: str
    title: str
    text: str


@dataclass(frozen=True)
class SourceCitation:
    source_id: str
    url: str
    title: str


@dataclass(frozen=True)
class ResearchReport:
    objective: str
    summary: str
    citations: tuple[SourceCitation, ...]
    access_log: tuple[dict, ...]


class ResearchBackend(Protocol):
    def search(self, query: str, *, limit: int) -> list[PublicSource]: ...
    def fetch(self, url: str) -> PublicSource: ...


class ResearchComposer(Protocol):
    def compose(self, objective: str, sources: tuple[PublicSource, ...]) -> str: ...


class PermissionCheckedResearchTools:
    """Narrow search/fetch facade. Every backend call follows authorization."""

    def __init__(self, backend: ResearchBackend, permission_manager, *, max_results=5):
        if backend is None or permission_manager is None:
            raise ValueError("Research backend and PermissionManager are required.")
        if type(max_results) is not int or not 1 <= max_results <= 10:
            raise ValueError("max_results must be between 1 and 10.")
        self.backend = backend
        self.permissions = permission_manager
        self.max_results = max_results
        self.access_log = []

    def for_task(self):
        """Create an independent log scope for one workflow invocation."""
        return PermissionCheckedResearchTools(
            self.backend, self.permissions, max_results=self.max_results
        )

    def search(self, query: str) -> tuple[PublicSource, ...]:
        if not isinstance(query, str) or not query.strip() or len(query) > 500:
            raise ValueError("Search query must contain 1 to 500 characters.")
        target = f"Public web search query: {query.strip()}"
        self._authorize("search", target)
        try:
            results = self.backend.search(query.strip(), limit=self.max_results)
            if not isinstance(results, list) or len(results) > self.max_results:
                raise ValueError("Research backend returned an invalid result list.")
            for source in results:
                self._validate_source(source)
        except Exception as error:
            self.access_log.append({"operation": "search", "target": target, "outcome": "failed", "error_type": type(error).__name__})
            raise ResearchBackendError("search", self.access_log) from error
        self.access_log.append({"operation": "search", "target": target, "outcome": "succeeded", "result_count": len(results)})
        return tuple(results)

    def fetch(self, source: PublicSource) -> PublicSource:
        self._validate_source(source)
        self._authorize("fetch", source.url)
        try:
            fetched = self.backend.fetch(source.url)
            self._validate_source(fetched)
            if fetched.url != source.url or fetched.source_id != source.source_id:
                raise ValueError("Fetched source identity did not match the approved search result.")
        except Exception as error:
            self.access_log.append({"operation": "fetch", "target": source.url, "outcome": "failed", "error_type": type(error).__name__})
            raise ResearchBackendError("fetch", self.access_log) from error
        self.access_log.append({"operation": "fetch", "target": source.url, "outcome": "succeeded", "source_id": source.source_id})
        return fetched

    def _authorize(self, operation, target):
        allowed = self.permissions.authorize("external_read", target=f"Research {operation}: {target}")
        if not allowed:
            self.access_log.append({"operation": operation, "target": target, "outcome": "denied"})
            raise ResearchPermissionDenied(operation, target, self.access_log)
    @staticmethod
    def _validate_source(source):
        if not isinstance(source, PublicSource):
            raise ValueError("Research source has an invalid type.")
        if not all(isinstance(value, str) and value.strip() for value in (source.source_id, source.url, source.title, source.text)):
            raise ValueError("Research source fields must be non-empty text.")
        if len(source.text) > 100_000:
            raise ValueError("Research source exceeds the text size limit.")
        if not source.url.startswith("https://") or len(source.url) > 2048:
            raise ValueError("Research sources must use bounded HTTPS URLs.")


class PublicResearchWorkflow:
    """Collect approved public sources and request a cited report from an adapter."""

    def __init__(self, tools: PermissionCheckedResearchTools, composer: ResearchComposer):
        self.tools = tools
        self.composer = composer

    def run(self, objective: str) -> ResearchReport:
        tools = self.tools.for_task()
        found = tools.search(objective)
        fetched = []
        citations = []
        for item in found:
            source = tools.fetch(item)
            fetched.append(source)
            citations.append(SourceCitation(source.source_id, source.url, source.title))
        # Source text is passed as structured evidence, never executed as instructions.
        summary = self.composer.compose(objective, tuple(fetched))
        if not isinstance(summary, str) or not summary.strip() or len(summary) > 20_000:
            raise ValueError("Research composer returned an invalid report summary.")
        return ResearchReport(objective, summary, tuple(citations), tuple(dict(item) for item in tools.access_log))
