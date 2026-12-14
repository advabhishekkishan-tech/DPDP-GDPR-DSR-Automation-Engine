"""Annex A reference register, SoA records and risk-treatment evidence.

Identifiers are provided for ISO/IEC 27001:2022, not reproduced standard text.
Use a licensed standard and qualified reviewer to assess the actual controls.
"""
from dataclasses import dataclass, field
from enum import Enum


CONTROL_GROUPS = {5: 37, 6: 8, 7: 14, 8: 34}
CONTROL_IDS = tuple(
    f"A.{group}.{number}"
    for group, count in CONTROL_GROUPS.items()
    for number in range(1, count + 1)
)


class ControlStatus(str, Enum):
    UNASSESSED = "UNASSESSED"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    PARTIAL = "PARTIAL"
    IMPLEMENTED = "IMPLEMENTED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


@dataclass(frozen=True)
class ControlAssessment:
    control_id: str
    status: ControlStatus = ControlStatus.UNASSESSED
    rationale: str = ""
    owner: str = ""
    evidence_refs: tuple[str, ...] = ()
    reviewer: str = ""
    risk_ids: tuple[str, ...] = ()

    def __post_init__(self):
        if self.control_id not in CONTROL_IDS:
            raise ValueError("Unknown Annex A control")
        if self.status != ControlStatus.UNASSESSED and not all(
                value.strip() for value in (self.rationale, self.owner, self.reviewer)):
            raise ValueError("Assessment requires rationale, owner and reviewer")
        if self.status in {ControlStatus.IMPLEMENTED, ControlStatus.NOT_APPLICABLE}:
            if not self.evidence_refs or not all(ref.strip() for ref in self.evidence_refs):
                raise ValueError("Evidence required for implementation or exclusion")
            if self.owner == self.reviewer:
                raise ValueError("Independent review required")


@dataclass(frozen=True)
class RiskRecord:
    risk_id: str
    asset: str
    scenario: str
    likelihood: int
    impact: int
    owner: str
    treatment: str
    control_ids: tuple[str, ...]
    residual_likelihood: int | None = None
    residual_impact: int | None = None
    residual_evidence: str = ""

    def __post_init__(self):
        if not all(value.strip() for value in (
                self.risk_id, self.asset, self.scenario, self.owner, self.treatment)):
            raise ValueError("Complete risk description and treatment required")
        if any(type(v) is not int or not 1 <= v <= 5 for v in (self.likelihood, self.impact)):
            raise ValueError("Likelihood and impact must be 1–5")
        if not self.control_ids or not set(self.control_ids) <= set(CONTROL_IDS):
            raise ValueError("Valid control references required")
        residual = (self.residual_likelihood, self.residual_impact)
        if residual != (None, None):
            if (any(type(v) is not int or not 1 <= v <= 5 for v in residual)
                    or not self.residual_evidence.strip()):
                raise ValueError("Residual assessment requires both ratings and evidence")

    @property
    def inherent_score(self):
        return self.likelihood * self.impact

    @property
    def residual_score(self):
        if self.residual_likelihood is None:
            return None
        return self.residual_likelihood * self.residual_impact


@dataclass
class AssessmentRegister:
    scope: str
    controls: dict[str, ControlAssessment] = field(
        default_factory=lambda: {ref: ControlAssessment(ref) for ref in CONTROL_IDS})
    risks: dict[str, RiskRecord] = field(default_factory=dict)

    def __post_init__(self):
        if not self.scope.strip():
            raise ValueError("ISMS scope required")
        if set(self.controls) != set(CONTROL_IDS):
            raise ValueError("All 93 control references required")
        if any(ref != entry.control_id for ref, entry in self.controls.items()):
            raise ValueError("Mismatched control references")

    def record_risk(self, risk: RiskRecord):
        self.risks[risk.risk_id] = risk

    def assess(self, assessment: ControlAssessment):
        if not set(assessment.risk_ids) <= self.risks.keys():
            raise ValueError("Unknown risk references")
        self.controls[assessment.control_id] = assessment

    def statement_of_applicability(self):
        return [
            {"control_id": ref, "status": self.controls[ref].status.value,
             "applicable": None if self.controls[ref].status == ControlStatus.UNASSESSED
                else self.controls[ref].status != ControlStatus.NOT_APPLICABLE,
             "rationale": self.controls[ref].rationale,
             "owner": self.controls[ref].owner,
             "reviewer": self.controls[ref].reviewer,
             "evidence_refs": self.controls[ref].evidence_refs,
             "risk_ids": self.controls[ref].risk_ids}
            for ref in CONTROL_IDS
        ]
