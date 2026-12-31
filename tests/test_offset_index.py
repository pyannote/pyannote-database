"""Files without placeholders are read through an offset index: one uri at a time"""

import gc
import os
import pickle

import pytest

from pyannote.database.loader import (
    BaseLoader,
    OffsetIndex,
    RTTMLoader,
    STMLoader,
    UEMLoader,
)
from pyannote.database.registry import Registry
from pyannote.database.util import load_rttm, load_uem

# u2 is split in two ranges, u1 has a non-SPEAKER line, the blank line is ignored
RTTM = """SPEAKER u1 1 0.0 1.0 <NA> <NA> A <NA> <NA>
LEXEME u1 1 0.2 0.1 <NA> <NA> hello <NA> <NA>
SPEAKER u1 1 3.0 1.5 <NA> <NA> B <NA> <NA>
SPEAKER u2 1 0.5 2.0 <NA> <NA> 007 <NA> <NA>

SPEAKER u3 1 0.123 0.456 <NA> <NA> A <NA> <NA>
SPEAKER u2 1 7.25 0.5 <NA> <NA> A <NA> <NA>
"""
UEM = "u1 1 0.0 10.0\nu2 1 0.0 5.0\nu1 1 20.0 30.0\nu3 1 0.0 1.0\n"
STM = ";; comment\nu1 1 A 0.0 1.0 hello\nu2 1 B 0.5 2.0 bonjour\n;; comment\nu1 1 B 3.0 4.5 world\n"


@pytest.fixture(autouse=True)
def empty_cache(monkeypatch):
    monkeypatch.setattr(OffsetIndex, "_cache", {})


@pytest.fixture
def files(tmp_path):
    for name, content in (("train.rttm", RTTM), ("train.uem", UEM), ("train.stm", STM)):
        (tmp_path / name).write_text(content)
    return tmp_path


def tracks(annotation):
    return sorted(annotation.itertracks(yield_label=True))


def test_rttm_same_as_load_rttm(files):
    loader = RTTMLoader(files / "train.rttm", index=True)
    for uri, expected in load_rttm(files / "train.rttm").items():
        assert sorted(
            (s, label) for s, _, label in expected.itertracks(yield_label=True)
        ) == sorted(
            (s, label)
            for s, _, label in loader({"uri": uri}).itertracks(yield_label=True)
        )
    assert loader.loaded_ == {}  # nothing kept in memory


def test_rttm_tracks_same_as_one_file_per_uri(files, tmp_path):
    (tmp_path / "u1.rttm").write_text(
        "".join(line + "\n" for line in RTTM.splitlines()[:3])
    )
    expected = load_rttm(tmp_path / "u1.rttm")["u1"]
    assert tracks(
        RTTMLoader(files / "train.rttm", index=True)({"uri": "u1"})
    ) == tracks(expected)


def test_uem_same_as_load_uem(files):
    loader = UEMLoader(files / "train.uem", index=True)
    for uri, expected in load_uem(files / "train.uem").items():
        assert list(loader({"uri": uri})) == list(expected)


def test_stm_same_as_meeteval(files):
    meeteval = pytest.importorskip("meeteval")
    expected = (
        meeteval.io.load(files / "train.stm", format="stm")
        .to_seglst()
        .groupby("session_id")
    )
    loader = STMLoader(files / "train.stm", index=True)
    for uri, seglst in expected.items():
        assert list(loader({"uri": uri})) == list(seglst)


def test_uri_not_in_file_is_empty(files):
    assert len(RTTMLoader(files / "train.rttm", index=True)({"uri": "u9"})) == 0
    assert len(UEMLoader(files / "train.uem", index=True)({"uri": "u9"})) == 0


def test_any_order(files):
    loader = RTTMLoader(files / "train.rttm", index=True)
    first = [tracks(loader({"uri": u})) for u in ("u3", "u1", "u2")]
    assert first == [tracks(loader({"uri": u})) for u in ("u3", "u1", "u2")]


def test_index_built_once_per_process(files, monkeypatch):
    built = []
    init = OffsetIndex.__init__
    monkeypatch.setattr(
        OffsetIndex, "__init__", lambda self, *a: built.append(a) or init(self, *a)
    )
    for _ in range(3):
        RTTMLoader(files / "train.rttm", index=True)({"uri": "u1"})
    assert len(built) == 1
    os.utime(files / "train.rttm", ns=(0, 0))  # changed on disk
    RTTMLoader(files / "train.rttm", index=True)({"uri": "u1"})
    assert len(built) == 2


def test_pickle(files):
    loader = RTTMLoader(files / "train.rttm", index=True)
    loader({"uri": "u1"})  # opens the file
    copy = pickle.loads(pickle.dumps(loader))
    assert tracks(copy({"uri": "u2"})) == tracks(loader({"uri": "u2"}))


def test_files_closed_when_loader_is_freed(files):
    loader = RTTMLoader(files / "train.rttm", index=True)
    loader({"uri": "u1"})
    opened = list(loader.files_.values())
    del loader
    gc.collect()
    assert all(f.closed for f in opened)


def test_loader_without_parse_is_not_indexed(files):
    class Custom(BaseLoader):
        def load(self, path):
            return load_rttm(path)

    loader = Custom(files / "train.rttm", index=True)
    assert loader.index_ is None and set(loader.loaded_) == {"u1", "u2", "u3"}


def test_registry_reads_through_the_index(files, monkeypatch):
    (files / "train.lst").write_text("u1\nu2\nu3\n")
    (files / "database.yml").write_text(
        "Protocols:\n  DB:\n    SpeakerDiarization:\n      Raw:\n"
        "        train: {uri: train.lst, annotation: train.rttm, annotated: train.uem}\n"
    )
    registry = Registry()
    registry.load_database(files / "database.yml")
    files_ = list(registry.get_protocol("DB.SpeakerDiarization.Raw").train())
    expected = load_rttm(files / "train.rttm")
    for f in files_:
        assert sorted(
            (s, label) for s, _, label in f["annotation"].itertracks(yield_label=True)
        ) == sorted(
            (s, label)
            for s, _, label in expected[f["uri"]]
            .crop(f["annotated"])
            .itertracks(yield_label=True)
        )
