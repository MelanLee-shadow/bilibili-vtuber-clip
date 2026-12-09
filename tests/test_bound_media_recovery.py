"""GC → cold consumer and normal recollection, with immutable-history controls."""
from __future__ import annotations

import hashlib
import json


from src.autoslice import bound_media_recovery as recovery


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_padded_writer_recipe_rebuilds_piece_then_copy(tmp_path, monkeypatch):
    monkeypatch.setenv('AUTOSLICE_BASE', str(tmp_path))
    source, piece, padded = (tmp_path/n for n in ('raw.mp4','piece.mp4','padded.mp4'))
    source.write_bytes(b'raw recording')
    expected = hashlib.sha256(b'piece bytes').hexdigest()
    piece.with_suffix('.provenance.json').write_text(json.dumps({
        'source_path':str(source), 'source_sha256':digest(source), 'start_ms':10,
        'end_ms':1000, 'output_path':str(piece), 'output_sha256':expected}))
    padded.with_suffix('.provenance.json').write_text(json.dumps({
        'inputs':[{'path':str(piece),'sha256':expected}],
        'output_path':str(padded),'output_sha256':expected}))
    from src.autoslice import recut_materialization
    writer = tmp_path/'synthetic_writer.py'
    writer.write_text('from pathlib import Path\nimport sys\nPath(sys.argv[1]).write_bytes(b"piece bytes")\n')
    monkeypatch.setattr(recut_materialization, '_accurate_reencode_recut_command',
        lambda **kw: ['python3', str(writer), str(kw['output_media'])])
    resolved = recovery.resolve_bound_media(padded, expected)
    assert digest(resolved) == expected and not piece.exists() and not padded.exists()
