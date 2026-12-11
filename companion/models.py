import re
from dataclasses import dataclass, field
from math import isfinite


@dataclass(frozen=True)
class Appraisal:
    relevance: float = .5
    novelty: float = 0
    valence: float = 0
    goal_alignment: float = 0
    controllability: float = .5
    certainty: float = .5
    urgency: float = 0
    value_fit: float = 0
    relationship_fit: float = 0
    social_exposure: float = 0
    event_source: str = "situation"
    responsibility: str = "none"
    choice_owner: str = "user"

    @classmethod
    def read(cls, data):
        attrs = {}
        for name, default in vars(cls()).items():
            value = data.get(name, default)
            if isinstance(default, str):
                permitted = {"event_source": ("self", "user", "situation"),
                             "responsibility": ("self", "user", "none"),
                             "choice_owner": ("self", "user", "shared")}
                attrs[name] = value if value in permitted[name] else default
            elif isinstance(value, (float, int)) and isfinite(value):
                lower = -1 if name in ("valence", "goal_alignment", "value_fit", "relationship_fit") else 0
                attrs[name] = min(1, max(lower, value))
        return cls(**attrs)


@dataclass(frozen=True)
class Hit:
    id: int
    topic: str
    content: str
    kind: str
    lexical: float
    cosine: float | None
    score: float


@dataclass
class Turn:
    message_id: int
    bubbles: list[str]
    inner_sense: str
    model: str
    effort: str
    model_ms: int
    hot_ms: int
    history_size: int
    anchors: list[str]
    hits: list[Hit]
    felt: str
    topic: str
    gateway_wait_ms: int | None = None
    output_tokens: int | None = None
    cold_status: str = field(default="pending")


INTERNAL_TAG = re.compile(r"<\s*(/?)\s*(think|analysis|reasoning|reasoning_content)\b[^>]*>", re.I)


def strip_internal(raw):
    """Discard provider-internal markup before any public rendering or storage."""
    visible = []
    depth = 0
    end = 0
    for tag in INTERNAL_TAG.finditer(raw):
        if tag[1]:
            if depth:
                depth -= 1
            else:
                # Some gateways omit an opening tag and start with the private block.
                visible.clear()
        else:
            if not depth:
                visible.append(raw[end:tag.start()])
            depth += 1
        end = tag.end()
    if not depth:
        visible.append(raw[end:])
    return "".join(visible)
