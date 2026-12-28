"""Bounded evidence selectors. Resolve their contents against Git at read time."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .errors import InvalidArgumentError, ScientistError
from .models import HEX_PATTERN, ID_PATTERN
from .repository import MAX_RESULT_BYTES, ResearchRepository
from .secret_paths import is_secret_path

# Only passive raster formats are served inline or selected as images.
IMAGE_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


class SelectedExperiment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=ID_PATTERN.pattern)
    commit: str = Field(pattern=HEX_PATTERN.pattern)


class FileTarget(SelectedExperiment):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str = Field(min_length=1, max_length=4096)
    # Only comparison pins can name another repository. Keep the active
    # excerpt's wire format unchanged when serializing the coordinates.
    alias: str | None = Field(
        default=None, exclude=True, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$"
    )

    def validate_target(self) -> None:
        if is_secret_path(self.path) or any(ord(c) < 32 for c in self.path):
            raise InvalidArgumentError("this file cannot be shared as agent context")

    def source(self, repo: ResearchRepository) -> str:
        return repo.read_text(self.id, self.path, commit=self.commit, reader=True).content


class TextExcerpt(FileTarget):
    """Half-open UTF-16 offsets, matching DOM ranges in the browser."""

    start: int = Field(ge=0, lt=MAX_RESULT_BYTES)
    end: int = Field(gt=0, le=MAX_RESULT_BYTES)

    def validate_target(self) -> None:
        super().validate_target()
        if not 0 < self.end - self.start <= 16_384:
            raise InvalidArgumentError("select between 1 and 16384 UTF-16 units")

    def resolve(self, repo: ResearchRepository) -> dict[str, Any]:
        # Return only committed source, never a client-supplied quotation or line number.
        source = self.source(repo)
        data = source.encode("utf-16-le")
        if self.end * 2 > len(data):
            raise InvalidArgumentError("excerpt outside the selected file")
        try:
            prefix = data[: self.start * 2].decode("utf-16-le")
            content = data[self.start * 2 : self.end * 2].decode("utf-16-le")
        except UnicodeDecodeError as exc:
            raise InvalidArgumentError("excerpt splits a Unicode character") from exc
        first = 1 + prefix.count("\n")
        return {
            **self.model_dump(),
            "type": "text",
            "start_line": first,
            "end_line": first + content[:-1].count("\n"),
            "content": content,
        }


def _bounded(value: Any) -> None:
    if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > 16_384:
        raise InvalidArgumentError("result exceeds 16 KiB; select a smaller passage in Source view")


class RowExcerpt(FileTarget):
    type: Literal["row"]
    record: int = Field(ge=1, le=100_001)
    header: bool

    def resolve(self, repo: ResearchRepository) -> dict[str, Any]:
        suffix = Path(self.path).suffix.lower()
        if suffix not in {".csv", ".tsv"} or (self.header and self.record == 1):
            raise InvalidArgumentError("expected a data record in a CSV or TSV file")
        stream = io.StringIO(self.source(repo).removeprefix("\ufeff"), newline="")
        reader = csv.reader(stream, delimiter="," if suffix == ".csv" else "\t", strict=True)
        columns: list[str] | None = None
        number = 0
        try:
            while True:
                start = reader.line_num + 1
                row = next(reader, None)
                if row is None:
                    break
                if not row:  # Same blank-record handling as the Explorer grid.
                    continue
                number += 1
                if columns is None:
                    columns = row
                if len(row) != len(columns) or len(row) > 256 or number * len(row) > 500_000:
                    raise InvalidArgumentError("invalid or oversized result table")
                if number == self.record:
                    names = columns if self.header else None
                    _bounded([names, row])
                    return {
                        **self.model_dump(),
                        "columns": names,
                        "values": row,
                        "start_line": start,
                        "end_line": reader.line_num,
                    }
        except csv.Error as exc:
            raise InvalidArgumentError("cannot read the selected record") from exc
        raise InvalidArgumentError("record outside the selected table")


class _Number(str):
    """Keep the exact scientific notation, significant zeros and large integer IDs."""


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise InvalidArgumentError("duplicate JSON keys; select the original source")
    return obj


def _invalid_number(_: str) -> None:
    raise InvalidArgumentError("invalid JSON number")


def _parse(source: str) -> Any:
    try:
        return json.loads(
            source.removeprefix("\ufeff"),
            parse_int=_Number,
            parse_float=_Number,
            parse_constant=_invalid_number,
            object_pairs_hook=_unique,
        )
    except (ValueError, RecursionError) as exc:
        raise InvalidArgumentError("invalid or deeply nested JSON") from exc


class JsonExcerpt(FileTarget):
    type: Literal["json"]
    pointer: str = Field(max_length=4096)

    def resolve(self, repo: ResearchRepository) -> dict[str, Any]:
        if not self.path.lower().endswith(".json"):
            raise InvalidArgumentError("expected a JSON file")
        pointer = self.pointer
        if (pointer and not pointer.startswith("/")) or re.search(r"~(?![01])", pointer):
            raise InvalidArgumentError("invalid JSON Pointer")
        if pointer.count("/") > 100:
            raise InvalidArgumentError("JSON Pointer exceeds 100 levels")
        value = _parse(self.source(repo))
        for token in pointer.split("/")[1:]:
            key = token.replace("~1", "/").replace("~0", "~")
            if isinstance(value, dict) and key in value:
                value = value[key]
            elif (
                isinstance(value, list)
                and re.fullmatch(r"0|[1-9][0-9]{0,6}", key)
                and int(key) < len(value)
            ):
                value = value[int(key)]
            else:
                raise InvalidArgumentError("JSON Pointer does not resolve")
        if isinstance(value, (list, dict)):
            raise InvalidArgumentError("select a scalar JSON value")
        # A JSON literal string preserves both type and numeric spelling in every CLI client.
        content = str(value) if isinstance(value, _Number) else json.dumps(value, ensure_ascii=True)
        _bounded(content)
        return {**self.model_dump(), "content": content}


def _image_info(data: bytes, mime: str) -> dict[str, Any]:
    valid = {
        "image/png": data.startswith(b"\x89PNG\r\n\x1a\n"),
        "image/jpeg": data.startswith(b"\xff\xd8\xff"),
        "image/gif": data.startswith((b"GIF87a", b"GIF89a")),
        "image/webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP",
    }
    if not valid[mime]:
        raise InvalidArgumentError("image signature does not match the selected media type")
    return {"mime": mime, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


class ImageExcerpt(FileTarget):
    type: Literal["image"]

    def resolve(self, repo: ResearchRepository) -> dict[str, Any]:
        mime = IMAGE_MEDIA_TYPES.get(Path(self.path).suffix.lower())
        if not mime:
            raise InvalidArgumentError("expected a supported raster image")
        data = repo.read_binary(self.id, self.path, commit=self.commit)
        return {**self.model_dump(), **_image_info(data, mime)}


class PlotExcerpt(FileTarget):
    type: Literal["plot"]
    cell: int = Field(ge=0, lt=200_000)
    output: int = Field(ge=0, lt=200_000)
    mime: Literal["image/png", "image/jpeg"]

    def resolve(self, repo: ResearchRepository) -> dict[str, Any]:
        if not self.path.lower().endswith(".ipynb"):
            raise InvalidArgumentError("expected a saved notebook")
        book = _parse(self.source(repo))
        try:
            if not isinstance(book["nbformat"], _Number) or book["nbformat"] != "4":
                raise ValueError
            cell = book["cells"][self.cell]
            if cell["cell_type"] != "code":
                raise ValueError
            raw = cell["outputs"][self.output]["data"][self.mime]
            if isinstance(raw, list) and all(type(item) is str for item in raw):
                raw = "".join(raw)
            if type(raw) is not str:
                raise ValueError
            data = base64.b64decode("".join(raw.split()), validate=True)
        except (KeyError, TypeError, IndexError, ValueError) as exc:
            raise InvalidArgumentError("invalid or missing saved notebook image") from exc
        return {**self.model_dump(), **_image_info(data, self.mime)}


Excerpt = TextExcerpt | RowExcerpt | JsonExcerpt | ImageExcerpt | PlotExcerpt


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    experiments: list[SelectedExperiment] = Field(max_length=10000)
    excerpt: Excerpt | None = None
    pinned_excerpts: list[Excerpt] = Field(default_factory=list, max_length=8)

    def validate_targets(
        self, active: str | None, repositories: dict[str, ResearchRepository]
    ) -> None:
        selected = {item.id: item.commit for item in self.experiments}
        if len(selected) != len(self.experiments):
            raise InvalidArgumentError("duplicate experiment")
        if self.excerpt:
            if "alias" in self.excerpt.model_fields_set:
                raise InvalidArgumentError("only comparison pins can specify a repository")
            if selected.get(self.excerpt.id) != self.excerpt.commit:
                raise InvalidArgumentError("excerpt must match a selected experiment and commit")
            self.excerpt.validate_target()
        # Pins outlive graph selections and can point to different commits of one ID.
        for i, pin in enumerate(self.pinned_excerpts):
            if "alias" not in pin.model_fields_set:
                # Legacy clients send unqualified pins for the active repository.
                if active is not None:
                    pin.alias = active
            elif active is None or pin.alias not in repositories:
                raise InvalidArgumentError(f"unknown repository for pin {i + 1}")
            pin.validate_target()
            if pin in self.pinned_excerpts[:i]:
                raise InvalidArgumentError("duplicate pinned excerpt")

    def resolve(
        self,
        repo: ResearchRepository,
        active: str | None,
        repositories: dict[str, ResearchRepository],
    ) -> dict[str, Any]:
        """Read the complete comparison or fail with the pin that needs attention."""
        result: dict[str, Any] = {"experiments": [item.model_dump() for item in self.experiments]}
        verified = set()
        pins = []
        for index, pin in enumerate(self.pinned_excerpts, 1):
            local = pin.alias == active
            try:
                resolved = pin.resolve(repo if pin.alias is None else repositories[pin.alias])
            except ScientistError as exc:
                name = f"{pin.alias}/{pin.id}" if pin.alias else pin.id
                raise InvalidArgumentError(
                    f"Cannot read pin {index} ({name} @ {pin.commit[:12]}): {exc.message}"
                ) from exc
            pins.append({**resolved, "alias": pin.alias} if pin.alias else resolved)
            # Even identical Git objects in a clone cannot verify the active branch.
            if local:
                verified.add((pin.id, pin.commit))
                if self.excerpt and pin.model_dump() == self.excerpt.model_dump():
                    result["excerpt"] = resolved
        if pins:
            result["pinned_excerpts"] = pins
        if self.excerpt and "excerpt" not in result:
            result["excerpt"] = self.excerpt.resolve(repo)
            verified.add((self.excerpt.id, self.excerpt.commit))
        for item in self.experiments:
            if (item.id, item.commit) not in verified:
                repo.resolve_revision(item.id, commit=item.commit)
        return result
