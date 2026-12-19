"""S114: an upload shows the sections it has found while the rest is made."""

from __future__ import annotations

import inspect

from nevo.content_parsing.service import ContentParsingService
from nevo.content_parsing.upload_worker import structure_so_far
from nevo.domain.content_parsing.entities import ParsedLessonModule, ParsedLessonSegment
from nevo.domain.intelligence.vocabulary import ContentModality, LessonContentType


def test_the_structure_is_reported_before_the_long_media_stage() -> None:
    source = inspect.getsource(ContentParsingService._parse)

    reported = source.index("_report_structure(on_structure")
    assert reported < source.index("UploadStage.PREPARING_ADAPTATIONS")


def test_the_found_structure_is_written_as_the_status_read_shows_it() -> None:
    segment = ParsedLessonSegment(
        segment_key="s1",
        content_type=LessonContentType.EXPLANATORY_TEXT,
        sequence_order=1,
        title="Heat",
        body="Heat moves.",
        available_modalities=(ContentModality.TEXT,),
    )
    module = ParsedLessonModule(title="Heat", segment_keys=("s1",))

    written = structure_so_far([segment], [module])

    assert written["segments"] == [
        {
            "segmentKey": "s1",
            "title": "Heat",
            "contentType": "explanatory_text",
            "sequenceOrder": 1,
            "estimatedMinutes": segment.estimated_minutes,
            "needsReview": False,
        }
    ]
    assert written["modules"][0]["segmentIds"] == ["s1"]
