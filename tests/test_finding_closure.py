"""Per-question workflow, durable resume and independent rejection controls."""
from __future__ import annotations

import ast
from pathlib import Path


from src.autoslice import finding_closure as c
from src.autoslice.finding_closure_ports import PreparedFinding, RetainedObject

SRT = "1\n00:00:00,000 --> 00:00:01,000\n旧字\n\n2\n00:00:01,000 --> 00:00:02,000\n第二句\n\n3\n00:00:02,000 --> 00:00:03,000\n保留\n"


def prepared(text, physical, cue):
    local = c.local_text_sha(text, (cue,))
    key = c.FindingKey(c.sha(physical), c.sha(physical + local))
    row = RetainedObject.from_value({'physical': physical, 'cue': cue})
    check = RetainedObject.from_value({'physical': physical, 'whole_clip_current_srt': text})
    materials = RetainedObject.from_value({'physical_question_sha256': key.physical,
        'materials_sha256': key.materials, 'local': local})
    spec = c.TaskSpec(key, (cue,), local, row.sha256, check.sha256, materials.sha256)
    return PreparedFinding(spec, row, check, materials)


def test_pure_core_import_guard_and_all_records_frozen():
    source = Path(c.__file__).read_text()
    tree = ast.parse(source)
    allowed = {'__future__','dataclasses','hashlib','json','typing','finding_lifecycle','jingting_chunker'}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(a.name in allowed for a in node.names)
        if isinstance(node, ast.ImportFrom):
            assert node.module in allowed
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {'open','exec','eval','input','print'}
    for value in vars(c).values():
        if isinstance(value, type) and value.__module__ == c.__name__ and hasattr(value, '__dataclass_params__'):
            assert value.__dataclass_params__.frozen
