import logging
import re
from collections.abc import Mapping
from functools import cache
from importlib import resources
from os.path import splitext
from pathlib import Path
from typing import Self

from pydantic import BaseModel, TypeAdapter

from ror_server_bot.ror_bot.enums import ActorType

logger = logging.getLogger(__name__)

filename_prefix_re = re.compile(
    r'(?:(?P<guid>[0-9a-f]{40})[-_])?(?:[^-]+UID-)?(?=.)'
)
"""The prefixes that the mod repository adds to a filename: a 40 digit
guid, or a short id such as `b6b0UID-`. Other hyphens are part of the
name."""


@cache
def load_truck_names() -> Mapping[str, str]:
    """Load the truck list that ships with the package. The file is only
    read on the first call.

    :return: The display names by filename.
    """
    file = resources.files('ror_server_bot') / 'truck_to_name.json'
    return TypeAdapter(dict[str, str]).validate_json(file.read_bytes())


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
        truck_names: Mapping[str, str],
        stream_name: str
    ) -> Self:
        """Creates a truck file from the name of an actor stream.

        :param truck_names: The display names by filename.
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

        name = truck_names.get(filename)
        if name is None:
            name = stem[prefix.end():] if prefix else stem

        return cls(
            filename=filename,
            bundle=bundle or None,
            guid=prefix['guid'] if prefix else None,
            name=name,
            type=actor_type,
        )
