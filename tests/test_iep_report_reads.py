"""S93: the SENCo's report views - names, sections, a PDF, the latest report
and editing one's own note."""

from __future__ import annotations

import io

import pypdf

from nevo.api.exports import report_sections
from nevo.intelligence.compliance_audit import render_text_pdf
from nevo.main import app


def test_a_report_is_split_at_its_headings() -> None:
    text = "Opening words.\n\n## Reading\nReads aloud well.\n\n### Next steps\n- Practise daily"

    sections = report_sections(text)

    assert [(s.heading, s.body) for s in sections] == [
        (None, "Opening words."),
        ("Reading", "Reads aloud well."),
        ("Next steps", "- Practise daily"),
    ]


def test_a_hashtag_without_a_space_is_not_a_heading() -> None:
    assert [s.heading for s in report_sections("#notaheading\nline")] == [None]


def test_the_pdf_keeps_every_line_across_pages() -> None:
    lines = [f"Line {n} " + "word " * 30 for n in range(120)]

    reader = pypdf.PdfReader(io.BytesIO(render_text_pdf("Learning support report", lines)))

    assert len(reader.pages) > 1
    text = " ".join(page.extract_text() for page in reader.pages)
    assert "Line 0 " in text and "Line 119 " in text
    assert "Page 1 of" in reader.pages[0].extract_text()


def test_the_new_reads_are_in_the_contract() -> None:
    spec = app.openapi()
    paths = spec["paths"]
    assert "get" in paths["/api/v1/exports/iep/{export_id}/report.pdf"]
    assert "get" in paths["/api/v1/students/{student_id}/iep-exports/latest"]
    assert "patch" in paths["/api/v1/exports/iep/{export_id}/annotations/{annotation_id}"]
    export = spec["components"]["schemas"]["IepExportResponse"]["properties"]
    assert {"requestedByName", "reviewedByName", "sections"} <= set(export)
