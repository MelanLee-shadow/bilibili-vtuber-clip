"""Offline fault injection at the ordinary review entry points. No provider I/O."""


SITES = ("funnel", "native", "independent", "construction", "materials",
         "discovery", "secondary_provider", "secondary_persistence")


def _raise_injected(error):
    raise error


# Deliberate refusals in the terminal/relisten reference closure share one type.
REVIEW_CONTRACT_MODULES = (
    'text/audience_text',
    'entity_audio_verifier',
    'finding_lifecycle',
    'independent_context_adjudication',
    'media_copy_provenance',
    'native_foreign_witness',
    'prompt_materials',
    'review_evidence_store',
    'semantic_retry_progress',
)


def test_review_path_has_no_untyped_reason_code_raises():
    """Catch literals, concatenation, f-strings and named validator reasons."""
    import ast
    from pathlib import Path
    import re
    root = Path(__file__).resolve().parents[1] / "src" / "autoslice"
    prefix = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]*)+")

    def reason_code(node):
        if isinstance(node, ast.Constant):
            return isinstance(node.value, str) and bool(prefix.match(node.value))
        if isinstance(node, ast.JoinedStr):
            return bool(node.values) and reason_code(node.values[0])
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return reason_code(node.left)
        if isinstance(node, ast.BoolOp):
            return any(reason_code(value) for value in node.values)
        # Named validator results are part of the same refusal protocol;
        # a new indirection must not bypass the literal/f-string guard.
        return any(isinstance(child, ast.Name) and child.id in {
            "reason", "reason_code", "error", "exhaustion_error",
        } for child in ast.walk(node))

    violations = []
    for module in REVIEW_CONTRACT_MODULES:
        for node in ast.walk(ast.parse((root / (module + ".py")).read_text())):
            if (isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)
                    and isinstance(node.exc.func, ast.Name) and node.exc.func.id == "ValueError"
                    and node.exc.args and reason_code(node.exc.args[0])):
                violations.append(f"{module}:{node.lineno}: {ast.unparse(node.exc)}")
    assert not violations, "untyped deliberate refusals: " + "; ".join(violations)
