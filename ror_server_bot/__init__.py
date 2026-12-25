from pathlib import Path

__version__ = '0.0.0'

RORNET_VERSION = 'RoRnet_2.45'
RORNET_MAX_MESSAGE_LENGTH = 8192
RORNET_MAX_PAYLOAD_LENGTH = RORNET_MAX_MESSAGE_LENGTH - 16 - 1
"""The longest payload that a server passes on. With the 16-byte header, a
message has to be shorter than `RORNET_MAX_MESSAGE_LENGTH`."""

PROJECT_DIRECTORY = Path(__file__).parent

TRUCK_TO_NAME_FILE = Path('truck_to_name.json')
