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

import io
import string
import warnings
import weakref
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

    trials = pd.read_table(file_trial, sep=r"\s+", names=["reference", "uri1", "uri2"])

    for _, reference, uri1, uri2 in trials.itertuples():
        yield {"reference": reference, "uri1": uri1, "uri2": uri2}


def find_shards(path: str | Path) -> list[Path]:
    """Find shards of a file

    Shards are numbered from 1 without gaps: `path`.part_1, `path`.part_2, ...

    Parameters
    ----------
    path : str or Path
        Path to the whole file (e.g. "train.rttm"), which may not exist.

    Returns
    -------
    shards : list of Path
        Existing shards, in order. Empty if there is none.

    Examples
    --------
    >>> find_shards("train.rttm")  # doctest: +SKIP
    [PosixPath('train.rttm.part_1'), PosixPath('train.rttm.part_2')]
    """

    path = Path(path)
    shards = []
    while (shard := path.with_name(f"{path.name}.part_{len(shards) + 1}")).is_file():
        shards.append(shard)
    return shards


class OffsetIndex:
    r"""Where the lines of each uri are, in a file or its shards

    One pass over the file(s) records, for each uri, the byte ranges of its
    lines: {uri: [(shard, start, end), ...]}. The lines of a uri can then be
    read without reading (or keeping in memory) the rest of the file.

    Lines of a uri are usually next to each other (one range), but may be
    spread over several ranges of the same shard.

    Parameters
    ----------
    paths : list of Path
        File, or its shards (e.g. train.rttm.part_1, train.rttm.part_2, ...).
    field : int
        Index of the uri among the whitespace-separated fields of a line.
    comment : bytes, optional
        Lines starting with `comment` are ignored (e.g. b";;" in STM files).

    Attributes
    ----------
    ranges_ : dict
        {uri: [(shard, start, end), ...]} dictionary, where `shard` is an index
        in `paths`, and `start` and `end` are positions in bytes.

    Raises
    ------
    ValueError
        If the lines of a uri are split across shards.

    Examples
    --------
    With "train.rttm" containing these three lines (43 bytes each):

        SPEAKER u1 1 0.0 1.0 <NA> <NA> A <NA> <NA>
        SPEAKER u1 1 3.0 1.5 <NA> <NA> B <NA> <NA>
        SPEAKER u2 1 0.5 2.0 <NA> <NA> A <NA> <NA>

    >>> index = OffsetIndex([Path("train.rttm")], field=1)
    >>> index.ranges_
    {'u1': [(0, 0, 86)], 'u2': [(0, 86, 129)]}
    >>> "u3" in index
    False
    >>> index.read("u2", files={})
    'SPEAKER u2 1 0.5 2.0 <NA> <NA> A <NA> <NA>\n'
    """

    # indexes shared by all loaders of a process: {(paths, field, comment): (mtimes, index)}
    _cache: dict = {}

    def __init__(self, paths: list[Path], field: int, comment: bytes | None = None):
        self.paths = paths
        self.ranges_: dict[str, list[tuple[int, int, int]]] = dict()

        for shard, path in enumerate(paths):
            # uris found so far in this shard: a uri that already has ranges but is
            # not in `seen` comes from a previous shard, i.e. it is split across shards
            seen: set[str] = set()
            end = 0
            with open(path, "rb") as f:
                for line in f:
                    start, end = end, end + len(line)
                    fields = line.split(maxsplit=field + 1)
                    if len(fields) <= field or (comment and line.startswith(comment)):
                        continue

                    uri = fields[field].decode()
                    ranges = self.ranges_.setdefault(uri, [])
                    if uri not in seen:
                        if ranges:
                            msg = f"{path} has uris already found in previous shards: ['{uri}']"
                            raise ValueError(msg)
                        seen.add(uri)

                    if ranges and ranges[-1][2] == start:
                        # line right after the previous one of this uri: extend its range
                        ranges[-1] = (shard, ranges[-1][1], end)
                    else:
                        ranges.append((shard, start, end))

    @classmethod
    def get(
        cls, path: str | Path, field: int, comment: bytes | None = None
    ) -> "OffsetIndex":
        """Get the index of a file, or of its shards when it does not exist

        The index is built once per process, and built again if files change.

        Parameters
        ----------
        path : str or Path
            Path to the file (e.g. "train.rttm").
        field : int
            Index of the uri among the whitespace-separated fields of a line.
        comment : bytes, optional
            Lines starting with `comment` are ignored.

        Returns
        -------
        index : OffsetIndex
            Index of the file, shared by all loaders of this file.

        Raises
        ------
        FileNotFoundError
            If there is neither a file nor shards.
        """
        path = Path(path)
        paths = [path] if path.is_file() else find_shards(path)
        if not paths:
            raise FileNotFoundError(f'Could not find file "{path}".')
        paths = [p.absolute() for p in paths]
        key = (tuple(paths), field, comment)
        mtimes = [p.stat().st_mtime_ns for p in paths]
        if key not in cls._cache or cls._cache[key][0] != mtimes:
            cls._cache[key] = (mtimes, cls(paths, field, comment))
        return cls._cache[key][1]

    def __contains__(self, uri: str) -> bool:
        return uri in self.ranges_

    def read(self, uri: str, files: dict) -> str:
        """Read the lines of a uri

        Parameters
        ----------
        uri : str
            Uri to read. Must be in the index.
        files : dict
            {shard: open binary file} dictionary. Files that are not open yet
            are opened and added to it, so that next calls can use them.

        Returns
        -------
        text : str
            Lines of `uri`, as they are in the file.
        """
        chunks = []
        for shard, start, end in self.ranges_[uri]:
            if shard not in files:
                files[shard] = open(self.paths[shard], "rb")
            f = files[shard]
            f.seek(start)
            chunks.append(f.read(end - start))
        return b"".join(chunks).decode()


def _close(files: dict):
    """Close files

    Parameters
    ----------
    files : dict
        {shard: open file} dictionary, emptied by this function.
    """
    for f in files.values():
        f.close()
    files.clear()


class BaseLoader:
    """Base loader for files with annotations of one or more uris (RTTM, UEM, STM)

    Subclasses implement `load` (parse a file) and `empty` (value of a uri
    missing from the file). A file that does not exist is loaded from its
    shards (e.g. train.rttm.part_1, train.rttm.part_2, ...) as a single file.

    With `index=True`, a file without placeholders is not parsed at once:
    an `OffsetIndex` records where the lines of each uri are, and only the
    lines of the requested uri are read and parsed (`parse`), at each call.
    Memory then does not grow with the size of the file.

    Parameters
    ----------
    path : str
        Path to file with optional ProtocolFile key placeholders
        (e.g. "/path/to/{database}/{subset}/{uri}.rttm")
    index : bool, optional
        Read files without placeholders through an offset index.
        Defaults to False (parse the whole file at once).

    Examples
    --------
    With the same "train.rttm" as in `OffsetIndex`:

    >>> loader = RTTMLoader("train.rttm", index=True)
    >>> print(loader({"uri": "u1"}))
    [ 00:00:00.000 -->  00:00:01.000] 0 A
    [ 00:00:03.000 -->  00:00:04.500] 1 B
    >>> loader.loaded_  # nothing is kept in memory
    {}

    By default, the whole file is parsed and kept in memory:

    >>> loader = RTTMLoader("train.rttm")
    >>> sorted(loader.loaded_)
    ['u1', 'u2']
    """

    # index of the uri among the fields of a line, and prefix of comment lines
    uri_field: int = 0
    comment: bytes | None = None

    def __init__(self, path: str | Path | None = None, index: bool = False):
        super().__init__()

        self.path = str(path)

        _, placeholders, _, _ = zip(*string.Formatter().parse(self.path))
        self.placeholders_ = set(placeholders) - set([None])

        self.index_: OffsetIndex | None = None
        self.files_: dict = dict()
        if self.placeholders_:
            # the path depends on the requested file: nothing to load yet
            self.loaded_ = dict()
        elif index and self.indexable():
            # only find where the lines of each uri are: they are parsed when requested
            self.loaded_ = dict()
            self.index_ = OffsetIndex.get(self.path, self.uri_field, self.comment)
            # close files opened by `OffsetIndex.read` once the loader is not used anymore
            weakref.finalize(self, _close, self.files_)
        else:
            # parse the whole file and keep it in memory
            self.loaded_ = self.load_shards(self.path)

    def indexable(self) -> bool:
        """Check whether files can be read through an offset index

        Returns
        -------
        indexable : bool
            True if the subclass implements `parse`.
        """
        return type(self).parse is not BaseLoader.parse

    def parse(self, text: str, uri: str) -> Any:
        """Parse the lines of one uri

        Parameters
        ----------
        text : str
            Lines of `uri`, as they are in the file.
        uri : str
            Uri of these lines.

        Returns
        -------
        value : Annotation, Timeline, or SegLST
            Same value as the one of `uri` in the output of `load`.
        """
        raise NotImplementedError

    def __getstate__(self):
        # open files are not pickled (they are opened again when needed)
        state = self.__dict__.copy()
        state["files_"] = dict()
        return state

    def __setstate__(self, state):
        self.__dict__.update(state)
        if self.index_ is not None:
            weakref.finalize(self, _close, self.files_)

    def load(self, path: str) -> dict[str, Any]:
        """Parse a whole file

        Parameters
        ----------
        path : str
            Path to the file.

        Returns
        -------
        loaded : dict
            {uri: value} dictionary.
        """
        raise NotImplementedError

    def empty(self, uri: str) -> Any:
        """Get the value of a uri missing from the file

        Parameters
        ----------
        uri : str
            Missing uri.

        Returns
        -------
        value : Annotation, Timeline, or SegLST
            Empty value (e.g. an annotation without any segment).
        """
        raise NotImplementedError

    def load_shards(self, path: str) -> dict[str, Any]:
        """Parse a whole file, or all its shards when it does not exist

        Parameters
        ----------
        path : str
            Path to the file.

        Returns
        -------
        loaded : dict
            {uri: value} dictionary.

        Raises
        ------
        FileNotFoundError
            If there is neither a file nor shards.
        ValueError
            If a uri is in several shards.
        """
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
        """Get the value of a file

        Parameters
        ----------
        file : ProtocolFile
            File with a "uri" key, and one key per placeholder of the path.

        Returns
        -------
        value : Annotation, Timeline, or SegLST
            Value of the file. Empty if its uri is missing from the loaded file.
        """
        uri = file["uri"]

        if self.index_ is not None:
            if uri not in self.index_:
                return self.empty(uri)
            return self.parse(self.index_.read(uri, self.files_), uri)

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

    uri_field = 1

    def load(self, path: str) -> dict[str, Annotation]:
        return load_rttm(path)

    def parse(self, text: str, uri: str) -> Annotation:
        return load_rttm(io.StringIO(text))[uri]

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

    uri_field = 0
    comment = b";;"

    def indexable(self) -> bool:
        # without MeetEval, `load` warns and STM files are not loaded
        return MEETEVAL_IS_AVAILABLE

    def parse(self, text: str, uri: str) -> "SegLST":
        lines = "".join(
            line for line in text.splitlines(keepends=True) if not line.startswith(";;")
        )
        return meeteval.io.STM.parse(lines).to_seglst()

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

    uri_field = 0

    def load(self, path: str) -> dict[str, Timeline]:
        return load_uem(path)

    def parse(self, text: str, uri: str) -> Timeline:
        return load_uem(io.StringIO(text))[uri]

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
