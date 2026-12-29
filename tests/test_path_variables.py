"""Environment variables in database.yml path templates."""

import yaml

from pyannote.database.file_finder import FileFinder
from pyannote.database.registry import Registry


def test_database_path_variables(tmp_path, monkeypatch):
    root = tmp_path / "shared data"
    root.mkdir()
    monkeypatch.setenv("DSDIR", str(root))
    # Only expand variables in configuration paths, never in file identifiers.
    monkeypatch.setenv("TRACK", "other")
    (root / "$TRACK.wav").touch()
    (root / "media.yml").write_text("Databases:\n  Example: ${DSDIR}/{uri}.wav\n")
    config = tmp_path / "database.yml"
    config.write_text("Requirements:\n  - $DSDIR/media.yml\n")
    registry = Registry()
    registry.load_database(config)
    finder = FileFinder(registry=registry)

    assert finder({"database": "Example", "uri": "$TRACK"}) == root / "$TRACK.wav"


def test_protocol_path_variables(tmp_path, monkeypatch):
    root = tmp_path / "annotations"
    root.mkdir()
    monkeypatch.setenv("DSDIR", "annotations")
    (root / "train.lst").write_text("one\ntwo\n")
    (root / "trial.txt").write_text("0 one two\n")
    (root / "one.rttm").write_text("SPEAKER one 1 0 1 <NA> <NA> alice <NA> <NA>\n")
    (root / "two.rttm").write_text("SPEAKER two 1 0 1 <NA> <NA> bob <NA> <NA>\n")
    subset = {
        "uri": "$DSDIR/train.lst",
        "annotation": "${DSDIR}/{uri}.rttm",
        "trial": "${DSDIR}/trial.txt",
    }
    spec = {"scope": "file", "train": subset}
    config = tmp_path / "database.yml"
    config.write_text(
        yaml.safe_dump(
            {"Protocols": {"Example": {"SpeakerVerification": {"Raw": spec}}}}
        )
    )
    registry = Registry()
    registry.load_database(config)
    protocol = registry.get_protocol("Example.SpeakerVerification.Raw")

    file = next(protocol.train())
    assert file["uri"] == "one"
    assert file["annotation"].labels() == ["alice"]

    (trial,) = protocol.train_trial()
    assert trial["file1"]["uri"] == "one"
    assert trial["file2"]["uri"] == "two"
    assert trial["file2"]["annotation"].labels() == ["bob"]
