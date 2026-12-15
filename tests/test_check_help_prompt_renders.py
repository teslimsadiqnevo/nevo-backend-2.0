"""The check help prompt renders with real variables.

Version 1 described its JSON in literal braces, which str.format_map reads
as fields: every production call failed with PromptVariablesError while the
tests, using a fake gateway, passed. This renders the shipped template.
"""

import importlib.util
import json
from pathlib import Path
from uuid import uuid4

from nevo.ai_gateway.prompts import PromptRenderer
from nevo.domain.ai_gateway.entities import PromptTemplate
from nevo.domain.ai_gateway.vocabulary import AiService

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "alembic/versions/20261212_0174_check_help_prompt_braces.py"
)


def test_the_shipped_check_help_prompt_renders():
    spec = importlib.util.spec_from_file_location("m0174", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    template = PromptTemplate(
        id=uuid4(),
        service=AiService.LESSON_GENERATION,
        name="content_check_help.default",
        version=2,
        system_template=module.SYSTEM,
        user_template=module.USER,
        required_variables=frozenset({"source_text", "questions"}),
    )
    rendered = PromptRenderer().render(
        template,
        {"source_text": "Osmosis {moves} water.", "questions": json.dumps({"help": []})},
    )
    assert "helpId" in rendered.system_instruction
    assert '{"help": []}' in rendered.user_content


def test_the_shipped_earlier_ideas_prompt_renders():
    path = MIGRATION.parent / "20261215_0181_earlier_ideas_prompt.py"
    spec = importlib.util.spec_from_file_location("m0181", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    template = PromptTemplate(
        id=uuid4(),
        service=AiService.LESSON_GENERATION,
        name="concept_prerequisites.default",
        version=1,
        system_template=module.SYSTEM,
        user_template=module.USER,
        required_variables=frozenset({"new_ideas", "earlier_ideas"}),
    )
    rendered = PromptRenderer().render(
        template,
        {"new_ideas": json.dumps([{"id": "a"}]), "earlier_ideas": json.dumps([{"id": "b"}])},
    )
    assert "earlierIds" in rendered.system_instruction


def test_the_shipped_calculation_support_prompt_renders():
    path = MIGRATION.parent / "20261215_0182_calculation_support_prompt.py"
    spec = importlib.util.spec_from_file_location("m0182", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    template = PromptTemplate(
        id=uuid4(),
        service=AiService.LESSON_GENERATION,
        name="calculation_support.default",
        version=1,
        system_template=module.SYSTEM,
        user_template=module.USER,
        required_variables=frozenset({"source_text", "steps_json"}),
    )
    rendered = PromptRenderer().render(
        template, {"source_text": "Area {is} 12.", "steps_json": json.dumps([{"stepId": "s1"}])}
    )
    assert "miniSteps" in rendered.system_instruction
