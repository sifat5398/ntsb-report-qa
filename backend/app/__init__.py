"""NTSB report Q&A backend."""

from app.guardrails.redaction import install as _install_log_redaction

__version__ = "0.1.0"

_install_log_redaction()  # before any log line can be written (T6, D-034)
