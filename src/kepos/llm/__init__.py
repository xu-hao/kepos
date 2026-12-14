"""Opt-in LLM learned-rule evaluation, rule discovery, and multi-backend failover."""

from __future__ import annotations

from kepos.llm.analyze import LlmAnalysisResult, ProposedRule, format_proposed_toml, run_llm_analysis
from kepos.llm.backends import Attempt, FailoverRunner, LlmBackend, LlmRuntimeError, build_backend
from kepos.llm.config import VALID_BACKENDS, BackendSpec, LlmOverrides, load_llm_backends
from kepos.llm.evidence import DEFAULT_MAX_BATCH_BYTES, DEFAULT_MAX_BATCHES, EvidenceBatch, EvidenceItem

__all__ = [
    "Attempt",
    "BackendSpec",
    "DEFAULT_MAX_BATCH_BYTES",
    "DEFAULT_MAX_BATCHES",
    "EvidenceBatch",
    "EvidenceItem",
    "FailoverRunner",
    "LlmAnalysisResult",
    "LlmBackend",
    "LlmOverrides",
    "LlmRuntimeError",
    "ProposedRule",
    "VALID_BACKENDS",
    "build_backend",
    "format_proposed_toml",
    "load_llm_backends",
    "run_llm_analysis",
]
