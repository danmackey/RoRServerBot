import json
import logging
import re
from os.path import splitext
from pathlib import Path
from typing import Self

from pydantic import BaseModel, TypeAdapter

from ror_server_bot.ror_bot.enums import ActorType

logger = logging.getLogger(__name__)

filename_prefix_re = re.compile(
    r'(?:(?P<guid>[0-9a-f]{40})[-_]|[0-9a-z]{4,5}UID-)(?=.)'
)
"""The prefix that the mod repository adds to a filename: a 40 digit
guid, or a short id such as `b6b0UID-`. Other hyphens are part of the
name."""


class TruckFile(BaseModel):
    filename: Path
    """The full filename of the .truck file including the extension, but
    not the bundle."""
    bundle: str | None = None
    """The ZIP file or folder that contains the file (optional)."""
    guid: str | None = None
    """The guid included in the filename (optional)."""
    name: str
    """The display name of the actor."""
    type: ActorType | None
    """The type of the actor, or None if the extension is unknown."""

    @classmethod
    def from_filename(
        cls,
        json_file: Path,
        stream_name: str
    ) -> Self:
        """Creates a truck file from the name of an actor stream.

        :param json_file: The json file to get the display name from.
        :param stream_name: The stream name, in the form `file.truck` or
            `bundle:file.truck`.
        :return: The truck file created from the stream name.
        """
        bundle, separator, filename = stream_name.partition(':')
        if not separator:
            bundle, filename = '', stream_name

        stem, extension = splitext(filename)
        try:
            actor_type = ActorType(extension.lower().removeprefix('.'))
        except ValueError:
            actor_type = None

        prefix = filename_prefix_re.match(stem)

        validator = TypeAdapter(dict[str, str])
        with open(json_file) as file:
            truck_filenames = validator.validate_python(json.load(file))
        name = truck_filenames.get(filename)
        if name is None:
            name = stem[prefix.end():] if prefix else stem

        return cls(
            filename=filename,
            bundle=bundle or None,
            guid=prefix['guid'] if prefix else None,
            name=name,
            type=actor_type,
        )
