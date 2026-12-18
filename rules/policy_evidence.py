"""Versioned policy evidence: exact citations, reviewed scope and rule bindings."""
from __future__ import annotations
import hashlib
import json
import re
from datetime import date
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse
from pydantic import BaseModel, ConfigDict, Field, model_validator


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True, str_min_length=1)


class Citation(Frozen):
    evidence_id: str
    document_id: str
    version: str
    source_type: Literal["RBI_REGULATION", "LENDER_POLICY"]
    issuer: str
    title: str
    source_uri: str
    document_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    locator: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    published_on: date | None = None
    effective_from: date
    effective_to: date | None = None
    products: tuple[str, ...] = Field(min_length=1)
    jurisdiction: str
    lender_types: tuple[str, ...] = Field(min_length=1)
    lender_id: str | None = None
    review_status: Literal["DRAFT", "APPROVED", "RETIRED"]
    reviewed_by: str | None = None
    reviewed_on: date | None = None

    @model_validator(mode="after")
    def check_source(self):
        if self.effective_to and self.effective_to <= self.effective_from:
            raise ValueError("Effective end is exclusive and must follow start")
        uri = urlparse(self.source_uri)
        if uri.scheme not in {"https", "repo", "urn"}:
            raise ValueError("Source URI must be an HTTPS, repository or URN reference")
        if self.source_type == "RBI_REGULATION":
            if self.issuer != "RBI" or uri.scheme != "https" or not (uri.hostname == "rbi.org.in" or (uri.hostname or "").endswith(".rbi.org.in")) or self.lender_id is not None:
                raise ValueError("RBI evidence requires an official HTTPS RBI source and issuer")
        elif not self.lender_id or self.issuer == "RBI":
            raise ValueError("Lender policy requires its own issuer and lender ID")
        if self.review_status == "APPROVED" and (not self.reviewed_by or not self.reviewed_on or not self.published_on):
            raise ValueError("Approved evidence needs a reviewer and review date")
        return self

    def applies(self, context):
        return (self.review_status == "APPROVED" and self.reviewed_on <= context.as_of
            and self.published_on <= context.as_of
            and self.effective_from <= context.as_of and (self.effective_to is None or context.as_of < self.effective_to)
            and context.product in self.products and context.jurisdiction == self.jurisdiction
            and context.lender_type in self.lender_types
            and (self.source_type == "RBI_REGULATION" or self.lender_id == context.lender_id))


class PolicyContext(Frozen):
    as_of: date
    product: str
    jurisdiction: str
    lender_type: str
    lender_id: str


class Binding(Frozen):
    binding_id: str
    rule: str
    product: str
    source_type: Literal["RBI_REGULATION", "LENDER_POLICY"]
    value_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    evidence_ids: tuple[str, ...] = Field(min_length=1)
    review_status: Literal["DRAFT", "APPROVED", "RETIRED"]
    reviewed_by: str | None = None
    reviewed_on: date | None = None


class Snapshot(Frozen):
    schema_version: Literal[1] = 1
    citations: tuple[Citation, ...]
    bindings: tuple[Binding, ...]

    @model_validator(mode="after")
    def validate_references(self):
        ids = [c.evidence_id for c in self.citations]
        if len(ids) != len(set(ids)) or len({b.binding_id for b in self.bindings}) != len(self.bindings):
            raise ValueError("Duplicate evidence or binding IDs")
        if any(set(b.evidence_ids) - set(ids) for b in self.bindings):
            raise ValueError("Binding refers to unknown evidence")
        return self


class EvidenceResult(Frozen):
    snapshot_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    context: PolicyContext
    citations: tuple[Citation, ...]
    bindings: tuple[Binding, ...]
    unresolved: tuple[str, ...] = ()


def load_snapshot(path):
    envelope = json.loads(Path(path).read_text(encoding="utf-8"))
    snapshot = Snapshot.model_validate(envelope["snapshot"])
    checksum = digest(snapshot.model_dump(mode="json"))
    if checksum != envelope["snapshot_sha256"]:
        raise ValueError("Policy snapshot checksum mismatch")
    return snapshot, checksum


def retrieve(snapshot, checksum, context, rule_values, query="", top_k=3):
    """Rank only applicable reviewed evidence; every executable rule needs a binding.

    Multiple applicable bindings require explicit resolution, regardless of text rank.
    No precedence between regulatory obligations and lender risk appetite is inferred.
    """
    applicable = {c.evidence_id: c for c in snapshot.citations if c.applies(context)}
    selected, bound, unresolved = {}, [], []
    documents = {}
    for c in applicable.values():
        documents.setdefault(c.document_id, set()).add((c.version, c.document_sha256))
    for document, versions in documents.items():
        if len(versions) > 1:
            unresolved.append(f"{document}: overlapping effective document versions")
    for rule, value in sorted(rule_values.items()):
        candidates = [b for b in snapshot.bindings if b.rule == rule and b.product == context.product
            and b.review_status == "APPROVED" and b.reviewed_by and b.reviewed_on and b.reviewed_on <= context.as_of
            and set(b.evidence_ids).issubset(applicable)]
        if len(candidates) != 1:
            unresolved.append(f"{rule}: {'conflicting' if candidates else 'missing'} reviewed applicable binding")
            continue
        binding = candidates[0]
        if binding.value_sha256 != digest(value) or any(applicable[i].source_type != binding.source_type for i in binding.evidence_ids):
            unresolved.append(f"{rule}: rule value or source classification differs from reviewed binding")
            continue
        bound.append(binding)
        selected.update({i: applicable[i] for i in binding.evidence_ids})
    # Supplemental context is ranked after filtering, without displacing bound citations.
    tokens = set(re.findall(r"\w+", query.lower()))
    ranked = sorted(applicable.values(), key=lambda c: (-len(tokens & set(re.findall(r"\w+", c.quote.lower()))), c.evidence_id))
    for citation in ranked[:max(0, top_k)]:
        selected[citation.evidence_id] = citation
    return EvidenceResult(snapshot_sha256=checksum, context=context,
        citations=tuple(selected.values()), bindings=tuple(bound), unresolved=tuple(unresolved))


def validate_result(result, rule_values):
    """Revalidate retrieved output at the orchestration boundary."""
    if result.unresolved:
        raise ValueError("; ".join(result.unresolved))
    if len({c.evidence_id for c in result.citations}) != len(result.citations) or any(not c.applies(result.context) for c in result.citations):
        raise ValueError("Citations are duplicated or inapplicable")
    for rule, value in rule_values.items():
        matches = [b for b in result.bindings if b.rule == rule and b.product == result.context.product]
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous rule binding")
        b = matches[0]
        citations = {c.evidence_id: c for c in result.citations}
        if (b.review_status != "APPROVED" or not b.reviewed_by or not b.reviewed_on or b.reviewed_on > result.context.as_of
            or b.value_sha256 != digest(value) or not set(b.evidence_ids).issubset(citations)
            or any(citations[i].source_type != b.source_type for i in b.evidence_ids)):
            raise ValueError("Unverified executable policy binding")
    return result
