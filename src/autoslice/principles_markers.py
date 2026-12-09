"""The one place that reads the class markers of the channel's pronoun section.

A bullet of §六 of the subtitle correction principles may end in `〔CLASS=token ...〕`, the machine-readable default of
a class of referent (manual_lane/entity_pronoun.py reads them with `markers`).  Text that is shown to a model is the
section without them: every reader that hands the principles to a model goes through `strip_markers`.
"""

from __future__ import annotations


from .base.principles_markers import strip_markers as strip_markers, markers as markers  # noqa: F401
