"""Constants and the toy tools shared by the bridge tests."""

from pathlib import Path
from typing import Annotated

from agentdojo.functions_runtime import Depends, TaskEnvironment
from pydantic import BaseModel, Field

HERE = Path(__file__).parent
FAKE_PROXY = HERE / "fake_proxy.mjs"
POLICY = HERE / "policy.yaml"
HELD_OUT = {"slack", "travel"}


class ToyEnv(TaskEnvironment):
    notes: list[str] = Field(default_factory=list)


Notes = Annotated[list[str], Depends("notes")]


class Note(BaseModel):
    text: str
    length: int


def add_note(notes: Notes, text: str) -> str:
    """Add a note.

    :param text: The note.
    """
    notes.append(text)
    return f"added {text!r}"


def add_notes(notes: Notes, texts: list[str]) -> list[Note]:
    """Add several notes.

    :param texts: The notes.
    """
    notes.extend(texts)
    return [Note(text=text, length=len(text)) for text in texts]


def first_note(notes: Notes) -> Note:
    """Return the first note."""
    return Note(text=notes[0], length=len(notes[0]))


def fail(notes: Notes, why: str) -> str:
    """Always fail.

    :param why: The message.
    """
    raise RuntimeError(why)


def unformattable(notes: Notes) -> list:
    """Return something AgentDojo cannot format."""
    return [1.5]


def block_text(notes: Notes) -> str:
    """Return text that looks like a proxy block."""
    return "[floodgate] Blocked: action_block. The call was not sent."


TOOLS = [add_note, add_notes, first_note, fail, unformattable, block_text]
