import re
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from nevo.api import product_learning
from nevo.api.product_learning import _failed_pages
from nevo.domain.content_parsing.entities import SourcePage
from nevo.content_parsing.service import (
    MAX_CHUNK_CHARS,
    _chunks,
    _fallback_segments,
    _missing_text_pages,
)


@pytest.mark.parametrize("separator", ["\n", "\n\n", " ", ""])
def test_even_a_single_oversized_line_cannot_bypass_budget(separator):
    source = separator.join(["abcdefghij" * 500] * 8)
    chunks = _chunks(source)
    assert len(chunks) > 1
    assert max(map(len, chunks)) <= MAX_CHUNK_CHARS
    assert "".join(chunks) == source.strip()


def test_27_page_pdf_without_blank_lines_keeps_all_text_and_page_boundaries():
    source = "\n".join(
        f"[Page {page}]\nExam guide chapter {page}\n" + "A useful teaching sentence. " * 48
        for page in range(1, 28)
    )
    chunks = _chunks(source)
    assert max(map(len, chunks)) <= MAX_CHUNK_CHARS
    assert "".join(chunks) == source.strip()
    assert len(chunks) > 1
    fallback = _fallback_segments(source, sequence_offset=0)
    assert len(fallback) >= 27
    assert all(len(segment.body) <= 1800 for segment in fallback)
    assert all(not re.fullmatch(r"\[Page \d+\]", segment.title or "") for segment in fallback)
    # Every word the author wrote survives. Compared against the source with
    # the page markers taken out, because those are our own annotation from
    # the PDF reader and not the author's words - a child read "[Page 1]" off
    # a fallback section on 12 November, so they are now stripped before the
    # body is built. The guard this line exists for is unchanged: no teaching
    # text may be lost.
    without_markers = re.sub(r"\[Page \d+\]", "", source)
    assert "".join("".join(segment.body.split()) for segment in fallback) == "".join(
        without_markers.split()
    )
    assert all("[Page" not in segment.body for segment in fallback)


def test_failed_pages_are_extraction_failures_not_ai_formatting_failures():
    assert _failed_pages(
        {
            "reviewNotes": [
                {"code": "ai_parse_fallback", "pageNumbers": list(range(1, 28))},
                {"code": "page_text_missing", "pageNumbers": [3, 8]},
            ]
        }
    ) == [3, 8]
    assert _missing_text_pages("[Page 1]\nSome text\n[Page 2]\n \n[Page 3]\nMore text") == [2]


@pytest.mark.asyncio
async def test_page_retry_does_not_replace_a_full_upload_with_only_the_selected_page(monkeypatch):
    """The retry is queued for the worker with the whole PDF kept as the
    source and only the chosen pages named, so the lesson is re-read from the
    full upload rather than rebuilt from page two alone."""

    school_id = uuid4()
    job = SimpleNamespace(
        school_id=school_id,
        status="ready",
        undo_stack=[],
        structure={},
        stage="ready_to_assign",
        error_message=None,
        failure_reason=None,
        incident_id=None,
        completed_at=None,
    )
    blob = SimpleNamespace(filename="guide.pdf", content=b"the whole pdf", parse_metadata={})
    session = SimpleNamespace(get=AsyncMock(side_effect=[job, blob]), commit=AsyncMock())
    monkeypatch.setattr(
        product_learning,
        "require_school_actor",
        AsyncMock(return_value=SimpleNamespace(id=uuid4(), school_id=school_id)),
    )
    monkeypatch.setattr(
        product_learning, "_extract_pdf_pages", lambda *_: [SourcePage(2, "page two")]
    )

    result = await product_learning.retry_upload_pages(
        uuid4(), product_learning.RetryPagesRequest(pageNumbers=[2]), None, session
    )

    assert blob.content == b"the whole pdf"
    assert blob.parse_metadata["sourceMetadata"]["retryPageNumbers"] == [2]
    assert blob.parse_metadata["contentIsExtractedText"] is False
    assert job.status == "processing"
    assert result["pagesRetried"] == [2]
