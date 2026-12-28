"""`annotation: train.rttm` loads train.rttm, or its shards train.rttm.part_1, ..."""

import pytest

from pyannote.database.registry import Registry

URIS = ["u1", "u2", "u3"]
RTTM = "SPEAKER {u} 1 {i}.0 1.0 <NA> <NA> spk_{u} <NA> <NA>\n"
UEM = "{u} 1 0.0 10.0\n"
YML = """Protocols:
  DB:
    SpeakerDiarization:
      Raw:
        train: {{uri: train.lst, annotation: "{dir}/{rttm}.rttm", annotated: {dir}/train.uem}}
"""


def _write(path, line="", uris=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(line.format(u=u, i=URIS.index(u)) for u in uris))


def _load(root, dir="whole", rttm="train"):
    """(annotation, annotated) of each uri, with tracks renamed (shards restart at 0)"""
    (root / "database.yml").write_text(YML.format(dir=dir, rttm=rttm))
    registry = Registry()
    registry.load_database(root / "database.yml")
    p = registry.get_protocol("DB.SpeakerDiarization.Raw")
    return [(f["annotation"].rename_tracks(), f["annotated"]) for f in p.train()]


@pytest.fixture
def root(tmp_path):
    (tmp_path / "train.lst").write_text("\n".join(URIS))
    for ext, line in {"rttm": RTTM, "uem": UEM}.items():
        _write(tmp_path / "whole" / f"train.{ext}", line, URIS)
        for n, uri in enumerate(URIS, start=1):
            _write(tmp_path / "sharded" / f"train.{ext}.part_{n}", line, [uri])
    return tmp_path


def test_shards_load_as_a_single_file(root):
    assert _load(root, "sharded") == _load(root)
    assert _load(root, "sharded", rttm="{subset}") == _load(root)  # templated path


def test_uri_in_no_shard_gets_an_empty_annotation(root):
    _write(root / "sharded" / "train.rttm.part_3")
    assert [len(annotation) for annotation, _ in _load(root, "sharded")] == [1, 1, 0]


def test_no_file_and_no_shard(root):
    _write(root / "whole" / "missing1.rttm", RTTM, URIS)  # not a shard of missing.rttm
    pytest.raises(FileNotFoundError, _load, root, rttm="missing")


def test_uri_in_two_shards(root):
    _write(root / "sharded" / "train.rttm.part_2", RTTM, URIS[:2])
    with pytest.raises(ValueError, match="u1"):
        _load(root, "sharded")
