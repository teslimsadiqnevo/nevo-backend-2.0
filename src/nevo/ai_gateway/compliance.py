import re

from nevo.domain.ai_gateway.entities import ComplianceResult
from nevo.domain.learner_profiles.vocabulary import PROHIBITED_SCHEMA_TERMS

PROHIBITED_RESPONSE_TERMS = PROHIBITED_SCHEMA_TERMS | frozenset(
    {
        "clinical",
        "diagnosed",
        "diagnoses",
        "impairment",
        "pathology",
        "patient",
        "syndrome",
        "treatment",
        "visual_learner",
        "auditory_learner",
        "kinesthetic_learner",
        "kinaesthetic_learner",
        "learning_style",
        "learning_styles",
        "visual_spatial_preference",
        "auditory_preference",
        "reading_writing_preference",
        "interactive_kinesthetic_preference",
        "processing_channel_preference",
    }
)


class ZeroTagCompliancePolicy:
    def __init__(self) -> None:
        self._patterns = {
            term: re.compile(
                rf"(?<!\w){r'[\s_-]+'.join(re.escape(part) for part in term.split('_'))}(?!\w)",
                re.IGNORECASE,
            )
            for term in PROHIBITED_RESPONSE_TERMS
        }

    def inspect(self, text: str) -> ComplianceResult:
        violations = frozenset(
            term for term, pattern in self._patterns.items() if pattern.search(text)
        )
        return ComplianceResult(
            allowed=not violations,
            violations=violations,
        )

    def sanitize(self, text: str) -> str:
        sanitized = text
        for pattern in self._patterns.values():
            sanitized = pattern.sub("observable learning need", sanitized)
        return sanitized


#: Appended to the prompt on a retry, so every word in it is a word the model
#: has just been shown and may well mirror back. It used to say "assign a
#: learning style to a person", and "learning style" is itself on the list
#: this policy rejects - so the instruction for fixing a violation invited
#: the next one. The same shape as the transfer prompt asking the model to
#: return "diagnosis", and the reason to state the rule without using the
#: words it forbids.
ZERO_TAG_REWRITE_INSTRUCTION = (
    "\n\nYour previous response violated Nevo's Zero-Tag policy. Rewrite it "
    "using only observable classroom activity and functional support. "
    "Do not mention or infer labels, and do not describe how a person learns "
    "as a fixed trait."
)
