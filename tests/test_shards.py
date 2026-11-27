"""`annotation: train.rttm` loads train.rttm, or its shards train1.rttm, train2.rttm, ..."""

import pytest

from pyannote.database.custom import resolve_shards
from pyannote.database.registry import Registry

URIS = ["u1", "u2", "u3"]
RTTM = "SPEAKER {u} 1 {i}.0 1.0 <NA> <NA> spk_{u} <NA> <NA>\n"
UEM = "{u} 1 0.0 10.0\n"
YML = """Protocols:
  DB:
    SpeakerDiarization:
      Raw:
        train: {{uri: train.lst, annotation: {dir}/{rttm}.rttm, annotated: {dir}/train.uem}}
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
            _write(tmp_path / "sharded" / f"train{n}.{ext}", line, [uri])
    return tmp_path


def test_shards_load_as_a_single_file(root):
    assert _load(root, "sharded") == _load(root)


def test_uri_in_no_shard_gets_an_empty_annotation(root):
    _write(root / "sharded" / "train3.rttm")
    assert [len(annotation) for annotation, _ in _load(root, "sharded")] == [1, 1, 0]


def test_no_file_and_no_shard(root):
    pytest.raises(FileNotFoundError, _load, root, rttm="missing")
    _write(root / "channel1.map")  # only RTTM, UEM and STM files have shards
    pytest.raises(FileNotFoundError, resolve_shards, root / "channel.map", root)


def test_name_ending_with_a_digit_is_a_file(root):
    _write(root / "whole" / "part1.rttm", RTTM, URIS[:1])
    assert [len(annotation) for annotation, _ in _load(root, rttm="part1")] == [1, 0, 0]
