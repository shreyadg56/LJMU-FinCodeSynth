"""Task specifications: one :class:`TaskSpec` = one task family (shared intent, SQL and/or Pandas
reference, independent oracle, contract and fixtures). Records are emitted per
(language × intent variant) by :mod:`fincode_synth.tasks.build`.

Identifiers (DESIGN.md §6):

* ``task_family_id`` – ``FCS2-<SRC>-<DOMAIN>-<n>`` (all variants and both languages of a task);
* ``task_id``        – ``<task_family_id>-<variant:02d>-<LANG>``;
* ``template_family_id`` – the generator template (or real-world task category) the family was
  instantiated from; whole template families are held out for the ``unseen_template`` slice.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

__all__ = ["INTENT_STYLES", "TASK_CATEGORIES", "DOMAINS", "DIFFICULTIES", "TaskSpec", "Variant"]

INTENT_STYLES = ("formal", "conversational", "abbreviated", "business_terminology", "ambiguous", "compound")
AMBIGUITY = ("unambiguous", "resolved_by_context", "requires_clarification")
TASK_CATEGORIES = ("loading", "filtering", "cleaning", "joining", "aggregation", "validation",
                   "reconciliation", "reshaping", "calculation")
DOMAINS = ("retail", "banking", "accounting", "trading", "risk", "regulatory", "corporate_reporting", "general")
DIFFICULTIES = ("basic", "intermediate", "advanced")

Oracle = Callable[[Mapping[str, list[dict[str, Any]]]], dict[str, Any]]


@dataclass
class Variant:
    style: str
    text: str
    ambiguity_status: str = "unambiguous"

    def __post_init__(self) -> None:
        if self.style not in INTENT_STYLES:
            raise ValueError(f"unknown intent style {self.style}")
        if self.ambiguity_status not in AMBIGUITY:
            raise ValueError(f"unknown ambiguity status {self.ambiguity_status}")


@dataclass
class TaskSpec:
    family_id: str
    template_id: str
    domain: str
    task_type: str
    task_category: str
    difficulty: str
    tables: list[str]
    variants: list[Variant]
    oracle: Oracle
    fixtures: list[str]
    schema_id: str
    sql: str | None = None
    pandas: str | None = None
    corpus_base: str = "finance"  # finance -> finance_sql / finance_python; or paired_financial
    source: dict[str, Any] = field(default_factory=dict)
    contract: dict[str, Any] = field(default_factory=dict)
    compare: dict[str, Any] = field(default_factory=dict)
    rule_ids: list[str] = field(default_factory=list)
    eval_tags: list[str] = field(default_factory=list)
    lineage: dict[str, Any] = field(default_factory=dict)
    business_context: dict[str, Any] = field(default_factory=dict)
    allow_degenerate: bool = False  # e.g. a data-quality check whose correct answer is "0 rows"
    ground_truth: str = "independent_oracle"

    def __post_init__(self) -> None:
        if self.domain not in DOMAINS:
            raise ValueError(f"{self.family_id}: unknown domain {self.domain}")
        if self.task_category not in TASK_CATEGORIES:
            raise ValueError(f"{self.family_id}: unknown task_category {self.task_category}")
        if self.difficulty not in DIFFICULTIES:
            raise ValueError(f"{self.family_id}: unknown difficulty {self.difficulty}")
        if not self.variants:
            raise ValueError(f"{self.family_id}: at least one intent variant is required")
        if self.sql is None and self.pandas is None:
            raise ValueError(f"{self.family_id}: no reference")
        if not self.fixtures:
            raise ValueError(f"{self.family_id}: no fixtures")

    def languages(self) -> list[str]:
        return [lang for lang, code in (("sql", self.sql), ("python", self.pandas)) if code is not None]
