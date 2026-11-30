"""How the parser is told to level a question.

One copy, so the WAEC level test (scripts/waec_level_test.py) checks the
words the parser actually sends rather than a paraphrase of them.
"""

LEVEL_RULE = (
    "propose masteryLevel "
    "as knowledge, application, or analysis. Knowledge tests recall "
    "or explanation; application uses the idea in a taught kind of "
    "situation; analysis compares, judges, or identifies a fault in an "
    "unfamiliar situation. Omit the field if the level is unclear. "
    "The proposed level requires teacher review."
)
