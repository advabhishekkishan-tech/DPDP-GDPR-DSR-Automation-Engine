"""Explicit schema classification; unknown data is restricted by default.

Legal tags are independent of operational sensitivity. This is a schema-based
policy component, not an AI detector or proof of anonymisation.
"""
from dataclasses import dataclass
from enum import Enum
from typing import Mapping


class DataClass(str, Enum):
    NON_PERSONAL = "NON_PERSONAL"
    PERSONAL = "PERSONAL"
    HIGH_RISK_PERSONAL = "HIGH_RISK_PERSONAL"
    ARTICLE_9 = "GDPR_ARTICLE_9"
    ARTICLE_10 = "GDPR_ARTICLE_10"
    CHILD_PERSONAL = "CHILD_PERSONAL"
    RESTRICTED = "RESTRICTED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class FieldPolicy:
    category: DataClass
    purposes: frozenset[str]
    retention_days: int
    legal_basis_ref: str = ""
    additional_condition_ref: str = ""

    def __post_init__(self):
        if self.retention_days <= 0 or not self.purposes:
            raise ValueError("Explicit purposes and positive retention period required")
        if self.category in {
            DataClass.PERSONAL, DataClass.HIGH_RISK_PERSONAL,
            DataClass.ARTICLE_9, DataClass.ARTICLE_10, DataClass.CHILD_PERSONAL
        } and not self.legal_basis_ref:
            raise ValueError("Personal data requires a recorded legal basis")
        if self.category in {
            DataClass.ARTICLE_9, DataClass.ARTICLE_10, DataClass.CHILD_PERSONAL
        } and not self.additional_condition_ref:
            raise ValueError("Additional legal condition/review required")


def classify_fields(record: Mapping[str, object],
                    schema: Mapping[str, FieldPolicy]) -> dict[str, DataClass]:
    return {
        name: schema[name].category if name in schema else DataClass.UNKNOWN
        for name in record
    }
