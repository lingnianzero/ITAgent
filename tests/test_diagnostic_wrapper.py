"""Regression for the timing wrapper's lost reviewer keyword arguments."""

import ast
from pathlib import Path


def test_full_chain_diagnostic_forwards_reviewer_options():
    path = Path(__file__).resolve().parents[1] / "scripts/diagnose-full-chain.py"
    tree = ast.parse(path.read_text())
    wrapper = next(node for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and node.name == "Model")
    captured = {}

    class Underlying:
        def bind_tools(self, schemas, **kwargs):
            captured.update(schemas=schemas, options=kwargs)
            return object()

    namespace = {"model": Underlying()}
    exec(compile(ast.Module(body=[wrapper], type_ignores=[]), str(path), "exec"), namespace)
    schemas = [{"function": {"name": "submit_review"}}]
    options = {"extra_body": {"max_tokens": 4096, "thinking": {"type": "disabled"}}}
    namespace["Model"]().bind_tools(schemas, **options)
    assert captured == {"schemas": schemas, "options": options}
