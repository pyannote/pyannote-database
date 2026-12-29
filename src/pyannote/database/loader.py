# The MIT License (MIT)

# Copyright (c) 2020-2025 CNRS
# Copyright (c) 2025- pyannoteAI

# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:

# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.

# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

# AUTHORS
# Hervé BREDIN
# Vincent BRIGNATZ

"""Data loaders"""

import string
import warnings
from pathlib import Path
from typing import Any

import pandas as pd
from pyannote.core import Annotation, Timeline

from pyannote.database.protocol.protocol import ProtocolFile
from pyannote.database.util import load_lab, load_rttm, load_uem

try:
    import meeteval.io
    from meeteval.io.seglst import SegLST

    MEETEVAL_IS_AVAILABLE = True

except ImportError:
    MEETEVAL_IS_AVAILABLE = False


def load_lst(file_lst):
    """Load LST file

    LST files provide a list of URIs (one line per URI)

    Parameter
    ---------
    file_lst : `str`
        Path to LST file.

    Returns
    -------
    uris : `list`
        List or uris
    """

    with open(file_lst) as fp:
        lines = fp.readlines()
    return [line.strip() for line in lines]


def load_trial(file_trial):
    """Load trial file

    Trial files provide a list of two URIs and their reference

    Parameter
    ---------
    file_trial : `str`
        Path to trial file.

    Returns
    -------
    list_trial : `list`
        List of trial
    """

    trials = pd.read_table(
        file_trial,
        sep=r"\s+",
        names=["reference", "uri1", "uri2"],
        dtype={"uri1": str, "uri2": str},
    )

    for _, reference, uri1, uri2 in trials.itertuples():
        yield {"reference": reference, "uri1": uri1, "uri2": uri2}


def find_shards(path: str | Path) -> list[Path]:
    """Find shards of `path` (path.part_1, path.part_2, ...), numbered from 1 without gaps"""

    path = Path(path)
    shards = []
    while (shard := path.with_name(f"{path.name}.part_{len(shards) + 1}")).is_file():
        shards.append(shard)
    return shards


class BaseLoader:
    """Base loader for files with annotations of one or more uris (RTTM, UEM, STM)

    Subclasses implement `load` (parse a file) and `empty` (value of a uri
    missing from the file). A file that does not exist is loaded from its
    shards (e.g. train.rttm.part_1, train.rttm.part_2, ...) as a single file.

    Parameters
    ----------
    path : str
        Path to file with optional ProtocolFile key placeholders
        (e.g. "/path/to/{database}/{subset}/{uri}.rttm")
    """

    def __init__(self, path: str | Path | None = None):
        super().__init__()

        self.path = str(path)

        _, placeholders, _, _ = zip(*string.Formatter().parse(self.path))
        self.placeholders_ = set(placeholders) - set([None])
        self.loaded_ = dict() if self.placeholders_ else self.load_shards(self.path)

    def load(self, path: str) -> dict[str, Any]:
        """Parse `path` into a {uri: value} dictionary"""
        raise NotImplementedError

    def empty(self, uri: str) -> Any:
        """Value of a uri missing from the file"""
        raise NotImplementedError

    def load_shards(self, path: str) -> dict[str, Any]:
        """Parse `path`, or its shards when it does not exist"""
        if Path(path).is_file() or not (shards := find_shards(path)):
            # whole file (raises FileNotFoundError when there is no shard either)
            return self.load(path)

        loaded = dict()
        for shard in shards:
            parsed = self.load(shard)
            # a uri split across shards would silently lose part of its annotations
            if repeated := loaded.keys() & parsed.keys():
                msg = f"{shard} has uris already found in previous shards: {sorted(repeated)}"
                raise ValueError(msg)
            loaded.update(parsed)
        return loaded

    def __call__(self, file: ProtocolFile) -> Any:
        uri = file["uri"]

        if uri in self.loaded_:
            return self.loaded_[uri]

        sub_file = {key: file[key] for key in self.placeholders_}
        loaded = self.load_shards(self.path.format(**sub_file))
        if uri not in loaded:
            loaded[uri] = self.empty(uri)

        # do not cache values when there is one file per "uri"
        # since loading it should be quite fast
        if "uri" in self.placeholders_:
            return loaded[uri]

        # when there is more than one uri in loaded file, cache them all
        # so that loading future "uri" will be instantaneous
        self.loaded_.update(loaded)

        return self.loaded_[uri]


class RTTMLoader(BaseLoader):
    """RTTM loader

    Can be used as a preprocessor.

    Parameters
    ----------
    path : str
        Path to RTTM file with optional ProtocolFile key placeholders
        (e.g. "/path/to/{database}/{subset}/{uri}.rttm")
    """

    def load(self, path: str) -> dict[str, Annotation]:
        return load_rttm(path)

    def empty(self, uri: str) -> Annotation:
        return Annotation(uri=uri)


class STMLoader(BaseLoader):
    """STM loader

    Parameters
    ----------
    path : str
        Path to STM file with optional AudioFile key placeholders
        (e.g. "/path/to/{database}/{subset}/{uri}.stm")
    """

    def load(self, path: str) -> dict[str, "SegLST"]:
        if not MEETEVAL_IS_AVAILABLE:
            warnings.warn("MeetEval is not available, STM files cannot be loaded.")
            return dict()

        seglst: SegLST = meeteval.io.load(path, format="stm").to_seglst()
        return dict(seglst.groupby("session_id"))

    def empty(self, uri: str) -> "SegLST":
        return SegLST([]) if MEETEVAL_IS_AVAILABLE else None


class UEMLoader(BaseLoader):
    """UEM loader

    Can be used as a preprocessor.

    Parameters
    ----------
    path : str
        Path to UEM file with optional ProtocolFile key placeholders
        (e.g. "/path/to/{database}/{subset}/{uri}.uem")
    """

    def load(self, path: str) -> dict[str, Timeline]:
        return load_uem(path)

    def empty(self, uri: str) -> Timeline:
        return Timeline(uri=uri)


class LABLoader:
    """LAB loader

    Parameters
    ----------
    path : str
        Path to LAB file with mandatory {uri} placeholder.
        (e.g. "/path/to/{uri}.lab")

        each .lab file contains the segments for a single audio file, in the following format:
        start end label

        ex.
        0.0 12.3456 sing
        12.3456 15.0 nosing
        ...
    """

    def __init__(self, path: str = None):
        super().__init__()

        self.path = str(path)

        _, placeholders, _, _ = zip(*string.Formatter().parse(self.path))
        self.placeholders_ = set(placeholders) - set([None])
        if "uri" not in self.placeholders_:
            raise ValueError("`path` must contain the {uri} placeholder.")

    def __call__(self, file: ProtocolFile) -> Annotation:
        uri = file["uri"]

        sub_file = {key: file[key] for key in self.placeholders_}
        return load_lab(self.path.format(**sub_file), uri=uri)


class MAPLoader:
    """Mapping loader

    For generic files with format :
    {uri} {value}

    Exemples :

        duration.map :

            filename1 60.0
            filename2 123.450
            filename3 32.400

        domain.map :

            filename1 radio
            filename2 radio
            filename3 phone

    Parameter
    ---------
    map : Path
        Path to mapping file
    """

    def __init__(self, mapping: Path):
        self.mapping = mapping

        names = ["uri", "value"]
        dtype = {
            "uri": str,
        }
        self.data_ = pd.read_csv(mapping, names=names, dtype=dtype, sep=r"\s+")

        # get colum 'value' dtype, allowing us to acces it during subset
        self.dtype = self.data_.dtypes["value"]

        if self.data_.duplicated(["uri"]).any():
            print(f"Found following duplicate key in file {mapping}")
            print(self.data_[self.data_.duplicated(["uri"], keep=False)])
            raise ValueError()

        self.data_ = self.data_.groupby("uri")

    def __call__(self, current_file: ProtocolFile) -> Any:
        uri = current_file["uri"]

        try:
            value = self.data_.get_group(uri).value.item()
        except KeyError:
            msg = f"Couldn't find mapping for {uri} in {self.mapping}"
            raise KeyError(msg)

        return value
