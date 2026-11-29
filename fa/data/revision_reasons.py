# -*- coding: utf-8 -*-
"""Revision reason vocabulary (QDII-D2 D2-10, ruling D-F).

Every new revision row must carry one of these reasons.  Rows written before
this batch keep their historical value and are never rewritten; the audit
report lists blanks and unknown values separately.
"""
from __future__ import annotations

REVISION_REASONS = ("pipeline-refresh", "restatement", "backfill", "manual-fix")
DEFAULT_REVISION_REASON = "pipeline-refresh"

__all__ = ["DEFAULT_REVISION_REASON", "REVISION_REASONS"]
