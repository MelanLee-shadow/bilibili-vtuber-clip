"""Provider execution observability, without changing evidence acceptance.

Subprocess/model results are synthetic. Real SC evidence is checked separately;
these tests never dispatch audio or treat a diagnostic as a quality verdict.
"""

from __future__ import annotations


import pytest


from src.autoslice import entity_audio_verifier as v


# These fixtures replace the original Google HTTP / AGY process boundary.
pytestmark = pytest.mark.usefixtures("legacy_gemini_transport")


@pytest.mark.parametrize("link_kind", ["symbolic", "hard"])
def test_diagnostic_does_not_overwrite_a_linked_file(tmp_path, link_kind):
    import os

    protected = tmp_path / "protected.json"
    protected.write_bytes(b"unchanged independent file")
    destination = tmp_path / "execution.json"
    if link_kind == "symbolic":
        destination.symlink_to(protected)
    else:
        os.link(protected, destination)
    v._write_execution_diagnostic(destination, {"diagnostic": True})
    assert protected.read_bytes() == b"unchanged independent file"
