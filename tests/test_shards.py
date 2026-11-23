"""`annotation: train.rttm` loads train.rttm, or its shards train1.rttm, train2.rttm, ..."""

import pytest

from pyannote.database.registry import Registry

URIS = ["u1", "u2", "u3", "u4", "u5"]


def _write(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _rttm(uris):
    return "".join(
        f"SPEAKER {u} 1 {URIS.index(u)}.0 1.0 <NA> <NA> spk_{u} <NA> <NA>\n"
        for u in uris
    )


def _uem(uris):
    return "".join(f"{u} 1 0.000 10.000\n" for u in uris)


def _load(root, protocol="DB.SpeakerDiarization.Raw", uri_list="train", rttm="train"):
    _write(root / "lists" / f"{uri_list}.lst", "\n".join(URIS) + "\n")
    _write(
        root / "database.yml",
        f"""
Protocols:
  DB:
    SpeakerDiarization:
      Raw:
        versions: {{original, refined}}
        scope: file
        train:
          uri: lists/{uri_list}.lst
          annotation: rttm/{{version}}/{rttm}.rttm
          annotated: uem/train.uem
""",
    )
    registry = Registry()
    registry.load_database(root / "database.yml")
    return {
        f["uri"]: (
            [
                (s, label)
                for s, _, label in f["annotation"].itertracks(yield_label=True)
            ],
            f["annotated"],
        )
        for f in registry.get_protocol(protocol).train()
    }


@pytest.fixture
def roots(tmp_path):
    """plain: every file whole; sharded: refined in 3 shards, the UEM in 2"""
    plain, sharded = tmp_path / "plain", tmp_path / "sharded"
    for version in ("original", "refined"):
        _write(plain / "rttm" / version / "train.rttm", _rttm(URIS))
    _write(plain / "uem" / "train.uem", _uem(URIS))
    _write(sharded / "rttm" / "original" / "train.rttm", _rttm(URIS))
    for n, uris in enumerate([URIS[:2], URIS[2:4], URIS[4:]], start=1):
        _write(sharded / "rttm" / "refined" / f"train{n}.rttm", _rttm(uris))
    _write(sharded / "uem" / "train1.uem", _uem(URIS[:3]))
    _write(sharded / "uem" / "train2.uem", _uem(URIS[3:]))
    return plain, sharded


@pytest.mark.parametrize("version", ["original", "refined"])
def test_shards_load_as_a_single_file(roots, version):
    plain, sharded = roots
    protocol = f"DB.SpeakerDiarization.Raw@{version}"
    assert _load(sharded, protocol) == _load(plain, protocol)


def test_uri_in_no_shard_gets_an_empty_annotation(roots):
    _, sharded = roots
    _write(sharded / "rttm" / "refined" / "train3.rttm")
    assert _load(sharded, "DB.SpeakerDiarization.Raw@refined")["u5"][0] == []


def test_no_file_and_no_shard(roots):
    _, sharded = roots
    with pytest.raises(FileNotFoundError):
        _load(sharded, rttm="missing")


def test_name_ending_with_a_digit_is_a_file(roots):
    """part1.rttm is loaded as is, not as shard 1 of part.rttm"""
    plain, _ = roots
    _write(plain / "rttm" / "original" / "part1.rttm", _rttm(URIS[:1]))
    _write(plain / "rttm" / "original" / "part2.rttm", _rttm(URIS[1:]))
    files = _load(plain, uri_list="part_one", rttm="part1")
    assert [uri for uri, (turns, _) in files.items() if turns] == ["u1"]
