#!/usr/bin/env python3
"""
small_dungeon.py
================

A complete, dependency-free text adventure engine plus a playable mini-dungeon.

Architecture
------------
``Item``                    a thing the player can see, carry, drop and use.
``LockedDoor``              a gated exit that needs an item, a flag, or both.
``Room``                    a place with a description, exits, items, locked doors.
``GameState``               all mutable player state: position, inventory, flags, history.
``GameEngine``              input parsing, command dispatch, world mutation, rendering.
``build_small_dungeon()``   a factory that assembles the demo world.

Nothing outside those objects is mutated: the engine owns the world, the state
owns the player, and every effect (item callbacks, dynamic descriptions) is a
pure function of those two.  There is no global mutable state.

Run it::

    python3 small_dungeon.py
"""

from __future__ import annotations

import re
import sys
import textwrap
from dataclasses import dataclass, field
from difflib import get_close_matches
from typing import (
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    TextIO,
    Tuple,
)

__all__ = [
    "Item",
    "LockedDoor",
    "Room",
    "GameState",
    "GameEngine",
    "build_small_dungeon",
    "main",
]

# --------------------------------------------------------------------------- #
# Type aliases
# --------------------------------------------------------------------------- #

#: Callback attached to an item; receives the engine so it may mutate the world.
ItemEffect = Callable[["GameEngine"], None]

#: Callable that renders a room description from the current game state.
DescriptionProvider = Callable[["GameState"], str]


# --------------------------------------------------------------------------- #
# Command / direction tables
# --------------------------------------------------------------------------- #

#: Maps every accepted verb (and abbreviation) onto a canonical command name.
COMMAND_ALIASES: Dict[str, str] = {
    # look
    "look": "look",
    "l": "look",
    "look_around": "look",
    # look at
    "examine": "look_at",
    "x": "look_at",
    "inspect": "look_at",
    "study": "look_at",
    "read": "look_at",
    # go
    "go": "go",
    "move": "go",
    "walk": "go",
    "head": "go",
    "travel": "go",
    "goto": "go",
    # take
    "take": "take",
    "get": "take",
    "grab": "take",
    "collect": "take",
    "pickup": "take",
    # drop
    "drop": "drop",
    "put": "drop",
    "discard": "drop",
    "leave": "drop",
    # inventory
    "inventory": "inventory",
    "inv": "inventory",
    "i": "inventory",
    "items": "inventory",
    "bag": "inventory",
    # use
    "use": "use",
    "pull": "use",
    "light": "use",
    "activate": "use",
    "apply": "use",
    "open": "use",
    # help
    "help": "help",
    "h": "help",
    "?": "help",
    "commands": "help",
    # history
    "history": "history",
    "hist": "history",
    "log": "history",
    "recent": "history",
    # quit
    "quit": "quit",
    "q": "quit",
    "exit": "quit",
    "bye": "quit",
}

#: Maps direction words and abbreviations onto canonical directions.
DIRECTION_ALIASES: Dict[str, str] = {
    "n": "north",
    "north": "north",
    "s": "south",
    "south": "south",
    "e": "east",
    "east": "east",
    "w": "west",
    "west": "west",
}

#: Leading-phrase rewrites applied before command resolution.
#: Order matters: the first matching prefix wins.
_PHRASE_REWRITES: Tuple[Tuple[str, str], ...] = (
    ("pick up ", "take "),
    ("pickup ", "take "),
    ("pick ", "take "),
    ("grab ", "take "),
    ("put down ", "drop "),
    ("put ", "drop "),
    ("examine ", "look at "),
    ("inspect ", "look at "),
    ("study ", "look at "),
    ("check ", "look at "),
    ("read ", "look at "),
    ("x ", "look at "),
    ("go to ", "go "),
    ("walk to ", "go "),
    ("head to ", "go "),
    ("move to ", "go "),
    ("travel to ", "go "),
    ("goto ", "go "),
)

#: Words that carry no meaning in an item reference ("take the key" -> "key").
_FILLER_WORDS: frozenset = frozenset(
    {"the", "a", "an", "some", "my", "our", "that", "this", "at", "to", "of"}
)


# --------------------------------------------------------------------------- #
# Generic helpers
# --------------------------------------------------------------------------- #

def framed(text: str, width: int = 64, border: str = "*", wrap: bool = True) -> str:
    """Return *text* wrapped inside a decorative ASCII frame.

    Args:
        text: The message to frame.  Paragraph breaks (blank lines) survive.
        width: Total width of the framed block, borders included.
        border: The single character used to draw the border.
        wrap: When True, paragraphs are re-flowed to fit inside the frame.

    Returns:
        A multi-line string ready to print.
    """
    inner = max(8, width - 4)
    if wrap:
        paragraphs = [p.strip() for p in text.strip().split("\n\n")]
        body = "\n\n".join(textwrap.fill(p, width=inner) for p in paragraphs)
    else:
        body = text.strip("\n")
    lines: List[str] = [border * width]
    lines.extend(f"{border} {line[:inner]:<{inner}} {border}" for line in body.split("\n"))
    lines.append(border * width)
    return "\n".join(lines)


def format_directions(directions: Iterable[str]) -> str:
    """Render an iterable of directions as readable prose ("north, east and west")."""
    ordered = list(directions)
    if not ordered:
        return "nowhere"
    if len(ordered) == 1:
        return ordered[0]
    return ", ".join(ordered[:-1]) + " and " + ordered[-1]


def _normalise(raw: str) -> str:
    """Lower-case, de-punctuate, collapse whitespace and apply phrase rewrites."""
    text = raw.strip().lower()
    text = text.replace("?", " ?")  # keep '?' addressable as 'help'
    text = re.sub(r"[^a-z0-9 ?]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    for old, new in _PHRASE_REWRITES:
        if text.startswith(old):
            text = (new + text[len(old):]).strip()
            break
    return text


def _strip_filler(text: str) -> str:
    """Drop leading filler words: "the rusted key" -> "rusted key"."""
    tokens = text.split()
    while tokens and tokens[0] in _FILLER_WORDS:
        tokens.pop(0)
    return " ".join(tokens)


def _resolve_command(token: str) -> Optional[str]:
    """Map a verb or abbreviation ("inv", "grab", "examine") to a canonical command.

    Exact aliases win; otherwise a unique prefix match is accepted.  Returns
    ``None`` when the token is unknown or ambiguous.
    """
    if token in COMMAND_ALIASES:
        return COMMAND_ALIASES[token]
    if len(token) < 2:
        return None
    matches = {
        canonical
        for alias, canonical in COMMAND_ALIASES.items()
        if alias.startswith(token)
    }
    if len(matches) == 1:
        return matches.pop()
    return None


def _resolve_direction(token: str) -> Optional[str]:
    """Map a direction word or abbreviation ("n", "nor") to a canonical direction.

    Returns ``None`` when the token is unknown or ambiguous.
    """
    if token in DIRECTION_ALIASES:
        return DIRECTION_ALIASES[token]
    if len(token) < 2:
        return None
    matches = {
        canonical
        for alias, canonical in DIRECTION_ALIASES.items()
        if alias.startswith(token)
    }
    if len(matches) == 1:
        return matches.pop()
    return None


def _score_item_match(query: str, item: "Item") -> int:
    """Score how well *query* refers to *item*; 0 means "no match", higher is better.

    The scoring is deliberately forgiving so that "key", "rusted key", "the key"
    and "rusty key" all find the same object.
    """
    q = " ".join(query.lower().split())
    if not q:
        return 0
    q_tokens = set(q.split())
    names = {n.strip().lower() for n in item.match_names if n.strip()}
    best = 0
    for name in names:
        n_tokens = set(name.split())
        if q == name:
            best = max(best, 1000)
        elif q in name:                      # "key"  in "rusted key"
            best = max(best, 800 - len(name))
        elif name in q:                      # "rusted key" in "take the rusted key"
            best = max(best, 750 - len(name))
        else:
            shared = q_tokens & n_tokens
            if shared:                       # "rusty key" vs "rusted key"
                best = max(best, 400 * len(shared) // max(len(q_tokens), len(n_tokens)))
            elif len(q) >= 3 and any(t.startswith(q) for t in n_tokens):
                best = max(best, 200)        # prefix: "coi" -> "coin"
    return best


# --------------------------------------------------------------------------- #
# Presentation constants
# --------------------------------------------------------------------------- #

#: Printed between turns.
SEPARATOR: str = "-" * 66

#: Printed when the player leaves the dungeon.
GOODBYE: str = "The dungeon closes behind you. Farewell, adventurer."

#: The title screen.  Built with ``framed`` so the borders always line up.
BANNER: str = framed(
    "\n".join(
        (
            # "SMALL"
            "            #### #...#  ###  #.... #....",
            "           #.... ## ## #...# #.... #....",
            "            ###  #.#.# ##### #.... #....",
            "               # #...# #...# #.... #....",
            "           ####  #...# #...# ##### #####",
            "",
            # "DUNGEON"
            "     ####  #...# #...#  #### #####  ###  #...#",
            "     #...# #...# ##..# #.... #.... #...# ##..#",
            "     #...# #...# #.#.# #..## ####  #...# #.#.#",
            "     #...# #...# #..## #...# #.... #...# #..##",
            "     ####  ###  #...#  ###  #####  ###  #...#",
            "",
            "     A pocket dungeon in one small Python file.",
        )
    ),
    width=58,
    border="=",
    wrap=False,
)

#: The secret ending, revealed by using the ancient scroll.
VICTORY_EPILOGUE: str = """
The scroll unrolls with the crackle of dry parchment. The ink is not ink at
all: it is the slow black of a very old night, and it moves when you do not
look directly at it.

You read the first word and the dungeon reads you back. You read the last word
and the dungeon forgets you. Somewhere far above, a door you never opened
clicks gently shut.

The secret was never the treasure. It was the reading.
"""

#: Shown by the ``help`` command.
HELP_TEXT: str = """\
Available commands
------------------
look                  describe the room you are standing in
look at <item>        examine something closely  (examine, x, inspect, read)
go <direction>        travel north / south / east / west  (or simply: n, s, e, w)
take <item>           pick something up  (grab, get)
drop <item>           leave something behind  (put)
inventory             list what you are carrying  (i, inv)
use <item>            activate an item  (pull, light, open)
history               show your last ten events
help                  show this message  (?)
quit                  leave the dungeon  (q, exit)

Tip: abbreviations work ("inv" is "inventory"), and so do prefixes when they
are unambiguous ("his" is "history")."""


# --------------------------------------------------------------------------- #
# World model
# --------------------------------------------------------------------------- #

@dataclass
class Item:
    """A discrete, interactable object in the world.

    Attributes:
        item_id: Stable identifier used by rooms, inventories and flags.
        name: Human readable name shown to the player.
        description: Text printed by ``look at``.
        aliases: Extra words the player may use to refer to this item.
        portable: False for scenery that cannot be picked up.
        on_take: Optional hook fired when the item enters the inventory.
        on_drop: Optional hook fired when the item leaves the inventory.
        on_use: Optional hook fired by the ``use`` command.
    """

    item_id: str
    name: str
    description: str
    aliases: Tuple[str, ...] = ()
    portable: bool = True
    on_take: Optional[ItemEffect] = None
    on_drop: Optional[ItemEffect] = None
    on_use: Optional[ItemEffect] = None

    @property
    def match_names(self) -> Tuple[str, ...]:
        """Every string a player might reasonably use to refer to this item."""
        return (self.item_id.replace("_", " "), self.name, *self.aliases)


@dataclass
class LockedDoor:
    """A gated exit between two rooms.

    A door opens automatically when the player carries ``required_item_id`` or
    when ``required_flag`` has been set; otherwise ``locked_message`` explains
    what is missing.

    Attributes:
        direction: The exit direction this door guards.
        required_item_id: Item the player must be carrying (may be ``None``).
        required_flag: Flag that must be set (may be ``None``).
        locked_message: Printed when the door cannot be opened.
        unlock_message: Printed when the door opens; may contain ``{item}``.
        is_locked: Mutable world state; the engine flips this to ``False``.
    """

    direction: str
    required_item_id: Optional[str] = None
    required_flag: Optional[str] = None
    locked_message: str = "The way is barred."
    unlock_message: str = "The way opens."
    is_locked: bool = True

    def can_be_unlocked_by(self, state: "GameState") -> bool:
        """Return True if the current state satisfies this door's requirement."""
        if self.required_flag is not None and state.get_flag(self.required_flag):
            return True
        return self.required_item_id is not None and state.has_item(self.required_item_id)


@dataclass
class Room:
    """A place in the dungeon.

    Attributes:
        room_id: Stable identifier used by exits.
        name: Human readable name.
        description: Static description (used when no provider is supplied).
        exits: Mapping of direction -> destination room id.
        items: Ids of the items currently lying in this room.
        locked_doors: Mapping of direction -> :class:`LockedDoor`.
        description_provider: Optional callable returning a state-dependent
            description; takes precedence over ``description``.
    """

    room_id: str
    name: str
    description: str
    exits: Dict[str, str] = field(default_factory=dict)
    items: List[str] = field(default_factory=list)
    locked_doors: Dict[str, LockedDoor] = field(default_factory=dict)
    description_provider: Optional[DescriptionProvider] = None

    def describe(self, state: "GameState") -> str:
        """Return this room's description, honouring a dynamic provider if present."""
        if self.description_provider is not None:
            return self.description_provider(state)
        return self.description

    def is_locked(self, direction: str) -> bool:
        """Return True if the exit in *direction* exists and is currently locked."""
        door = self.locked_doors.get(direction)
        return door is not None and door.is_locked

    def exit_list(self) -> str:
        """Return a prose list of this room's exits."""
        return format_directions(self.exits)


# --------------------------------------------------------------------------- #
# Player state
# --------------------------------------------------------------------------- #

@dataclass
class GameState:
    """All mutable state belonging to the player.

    Attributes:
        current_room_id: Id of the room the player occupies.
        inventory: Ids of the items being carried, in pickup order.
        visited_rooms: Ids of every room ever entered.
        flags: Named boolean events (e.g. ``"secret_passage_open"``).
        history: Every message and command echoed during the session.
    """

    current_room_id: str
    inventory: List[str] = field(default_factory=list)
    visited_rooms: Set[str] = field(default_factory=set)
    flags: Dict[str, bool] = field(default_factory=dict)
    history: List[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Seed the well-known flags so callers never hit a KeyError."""
        self.flags.setdefault("won", False)
        self.flags.setdefault("quit", False)

    # -- flags -------------------------------------------------------------

    def set_flag(self, name: str, value: bool = True) -> None:
        """Set a boolean event flag."""
        self.flags[name] = bool(value)

    def get_flag(self, name: str) -> bool:
        """Return the value of a flag; unknown flags are False."""
        return bool(self.flags.get(name, False))

    # -- inventory ---------------------------------------------------------

    def has_item(self, item_id: str) -> bool:
        """Return True if the player is carrying *item_id*."""
        return item_id in self.inventory

    def add_item(self, item_id: str) -> None:
        """Add *item_id* to the inventory (idempotent)."""
        if item_id not in self.inventory:
            self.inventory.append(item_id)

    def remove_item(self, item_id: str) -> bool:
        """Remove *item_id* from the inventory; return True if it was there."""
        if item_id in self.inventory:
            self.inventory.remove(item_id)
            return True
        return False

    # -- history -----------------------------------------------------------

    def record(self, message: str) -> None:
        """Append a message to the history log."""
        self.history.append(message)

    def recent(self, count: int = 10) -> List[str]:
        """Return the last *count* history entries, oldest first."""
        if count <= 0:
            return []
        return self.history[-count:]


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #

class GameEngine:
    """Parses player input, routes commands, mutates state and renders output.

    The engine owns the world (rooms and items) and the :class:`GameState`.
    All output goes to the ``output`` stream, which makes the engine easy to
    drive from tests or a GUI without touching ``print`` anywhere else.
    """

    #: How many entries the ``history`` command shows.
    HISTORY_LENGTH: int = 10
    #: Minimum score for an item reference to be accepted.
    MIN_MATCH_SCORE: int = 120
    #: Width used when wrapping item descriptions.
    WRAP_WIDTH: int = 72

    def __init__(
        self,
        rooms: Mapping[str, Room],
        items: Mapping[str, Item],
        state: GameState,
        *,
        output: TextIO = sys.stdout,
        prompt: str = "> ",
        on_quit: Optional[Callable[["GameEngine"], None]] = None,
    ) -> None:
        """Build an engine around a world and a player state.

        Args:
            rooms: Every room in the world, keyed by room id.
            items: Every item in the world, keyed by item id.
            state: The player's state.
            output: Stream that all game output is written to.
            prompt: The input prompt.
            on_quit: Optional hook invoked (with this engine) just before quitting.

        Raises:
            ValueError: If the world references unknown rooms or items.
        """
        self.rooms: Dict[str, Room] = dict(rooms)
        self.items: Dict[str, Item] = dict(items)
        self.state: GameState = state
        self._output: TextIO = output
        self._prompt: str = prompt
        self._on_quit = on_quit
        self._running: bool = False
        self._commands: Dict[str, Callable[[str], None]] = {
            "look": self._cmd_look,
            "look_at": self._cmd_look_at,
            "go": self._cmd_go,
            "take": self._cmd_take,
            "drop": self._cmd_drop,
            "inventory": self._cmd_inventory,
            "use": self._cmd_use,
            "help": self._cmd_help,
            "history": self._cmd_history,
            "quit": self._cmd_quit,
        }
        self._validate_world()

    # -- construction helpers ---------------------------------------------

    def _validate_world(self) -> None:
        """Check that every reference in the world resolves; raises ValueError."""
        for room in self.rooms.values():
            for direction, target in room.exits.items():
                if target not in self.rooms:
                    raise ValueError(
                        f"Room '{room.room_id}' leads '{direction}' to unknown room '{target}'."
                    )
            for door in room.locked_doors.values():
                if door.direction not in room.exits:
                    raise ValueError(
                        f"Room '{room.room_id}' locks a '{door.direction}' door that has no exit."
                    )
                if door.required_item_id is not None and door.required_item_id not in self.items:
                    raise ValueError(
                        f"Room '{room.room_id}' requires unknown item '{door.required_item_id}'."
                    )
        for room in self.rooms.values():
            for item_id in room.items:
                if item_id not in self.items:
                    raise ValueError(
                        f"Room '{room.room_id}' holds unknown item '{item_id}'."
                    )
        for item_id in self.state.inventory:
            if item_id not in self.items:
                raise ValueError(f"Inventory holds unknown item '{item_id}'.")
        if self.state.current_room_id not in self.rooms:
            raise ValueError(f"State starts in unknown room '{self.state.current_room_id}'.")

    # -- public API --------------------------------------------------------

    @property
    def current_room(self) -> Room:
        """The room the player currently occupies."""
        return self.rooms[self.state.current_room_id]

    @property
    def is_running(self) -> bool:
        """True while the read-eval-print loop should keep going."""
        return self._running

    def show_banner(self) -> None:
        """Print the title banner (not recorded in the history)."""
        print(BANNER, file=self._output)

    def emit(self, text: str, *, record: bool = True) -> None:
        """Print *text* to the output stream and append it to the history.

        Args:
            text: The message to display.
            record: When False the message is displayed but not logged.
        """
        print(text, file=self._output)
        if record and text.strip():
            self.state.record(text)

    def unlock_door(self, room_id: str, direction: str) -> bool:
        """Open a locked door, printing its unlock message.

        Args:
            room_id: The room the door belongs to.
            direction: The guarded exit direction.

        Returns:
            True if the door is now open (or already was), False if no such door.
        """
        room = self.rooms[room_id]
        door = room.locked_doors.get(direction)
        if door is None:
            return False
        if not door.is_locked:
            return True
        door.is_locked = False
        item = self.items.get(door.required_item_id or "")
        self.emit(door.unlock_message.format(item=item.name if item else "key"))
        return True

    def parse(self, raw: str) -> Tuple[str, str]:
        """Normalise a raw input line into a ``(command, argument)`` pair.

        Handles case, punctuation, abbreviations, synonyms and multi-word
        phrases.  The returned command is a canonical name, or the raw verb
        when nothing matched (so the caller can suggest something).

        Args:
            raw: The line exactly as the player typed it.

        Returns:
            A two-tuple of canonical command and cleaned argument.
        """
        text = _normalise(raw)
        if not text:
            return "", ""
        verb, _, rest = text.partition(" ")
        rest = _strip_filler(rest.strip())

        command = _resolve_command(verb)
        if command is not None:
            return command, rest

        direction = _resolve_direction(verb)
        if direction is not None:
            return "go", direction

        # A direction may also arrive as the argument: "go north".
        if command == "go":
            first = rest.split(" ")[0] if rest else ""
            resolved = _resolve_direction(first)
            return "go", resolved if resolved is not None else rest

        return verb, rest

    def handle_input(self, raw: str) -> bool:
        """Execute one line of player input.

        Args:
            raw: The line exactly as typed.

        Returns:
            False when the game should stop, True otherwise.
        """
        command, argument = self.parse(raw)
        self.emit(SEPARATOR, record=False)
        self.emit(f"> {raw.strip()}")

        handler = self._commands.get(command)
        if handler is None:
            self._unknown_command(command)
        else:
            handler(argument)
        return self._running

    def run(self) -> int:
        """Run the read-eval-print loop until the player quits.

        Returns:
            A process exit code (always 0; leaving is a victory of its own).
        """
        self._running = True
        self.describe_room()
        while self._running:
            try:
                raw = input(self._prompt)
            except (EOFError, KeyboardInterrupt):
                print(file=self._output)
                self.emit(GOODBYE)
                self._running = False
            else:
                self._running = self.handle_input(raw)
        return 0

    def describe_room(self) -> None:
        """Print the full description of the current room, its items and exits."""
        room = self.current_room
        first_visit = room.room_id not in self.state.visited_rooms
        self.state.visited_rooms.add(room.room_id)

        lines: List[str] = [room.name, "=" * len(room.name), room.describe(self.state)]
        if first_visit:
            lines.append("(A new place. You make a note of it.)")
        found = self._room_items()
        if found:
            lines.append("")
            lines.append("You notice: " + ", ".join(item.name for item in found) + ".")
        if room.exits:
            lines.append(f"Exits: {room.exit_list()}")
        self.emit("\n".join(lines))

    # -- internal helpers --------------------------------------------------

    def _room_items(self) -> List[Item]:
        """Return the items currently lying in the current room."""
        return [self.items[item_id] for item_id in self.current_room.items]

    def _carried_items(self) -> List[Item]:
        """Return the items currently in the inventory."""
        return [self.items[item_id] for item_id in self.state.inventory]

    def _available_items(self) -> List[Item]:
        """Return every item the player could interact with right now."""
        seen: Set[str] = set()
        result: List[Item] = []
        for item in self._carried_items() + self._room_items():
            if item.item_id not in seen:
                seen.add(item.item_id)
                result.append(item)
        return result

    def _find_item(self, query: str, candidates: Sequence[Item]) -> Optional[Item]:
        """Resolve a player's phrase to an item among *candidates*.

        Prints a clarification request when the phrase is ambiguous and returns
        ``None``.  Returns ``None`` when nothing matches.
        """
        scored = [
            (_score_item_match(query, item), item)
            for item in candidates
        ]
        scored = [(score, item) for score, item in scored if score >= self.MIN_MATCH_SCORE]
        if not scored:
            return None
        best = max(score for score, _ in scored)
        winners = [item for score, item in scored if score == best]
        if len(winners) > 1:
            self.emit(
                "Which one do you mean? " + " / ".join(w.name for w in winners) + "?"
            )
            return None
        return winners[0]

    def _unknown_command(self, verb: str) -> None:
        """Explain that a command was not understood, with a helpful suggestion."""
        if not verb:
            self.emit("Say something! Type 'help' if you are lost.")
            return
        suggestions = get_close_matches(verb, list(COMMAND_ALIASES), n=3, cutoff=0.6)
        hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
        self.emit(f"You can't '{verb}'.{hint} Type 'help' for a list of commands.")

    def _attempt_unlock(self, room: Room, direction: str) -> bool:
        """Try to open a locked exit using what the player carries.

        Returns:
            True if the player may pass, False if the door stayed shut.
        """
        door = room.locked_doors.get(direction)
        if door is None or not door.is_locked:
            return True
        if door.can_be_unlocked_by(self.state):
            self.unlock_door(room.room_id, direction)
            return True
        self.emit(door.locked_message)
        return False

    # -- command implementations ------------------------------------------

    def _cmd_look(self, argument: str) -> None:
        """``look`` - describe the room, or examine a named item."""
        target = argument.strip()
        if not target or target in {"around", "about", "room", "here"}:
            self.describe_room()
            return
        words = target.split()
        if len(words) == 1:
            direction = _resolve_direction(words[0])
            if direction is not None and direction in self.current_room.exits:
                destination = self.rooms[self.current_room.exits[direction]]
                self.emit(f"To the {direction} lies the {destination.name}.")
                return
        self._cmd_look_at(target)

    def _cmd_look_at(self, argument: str) -> None:
        """``look at <item>`` - print an item's description."""
        if not argument:
            self.emit("Look at what?")
            return
        item = self._find_item(argument, self._available_items())
        if item is None:
            self.emit(f"You see no {argument} here.")
            return
        body = textwrap.fill(
            item.description,
            width=self.WRAP_WIDTH,
            initial_indent="  ",
            subsequent_indent="  ",
        )
        self.emit(f"{item.name}:\n{body}")

    def _cmd_go(self, argument: str) -> None:
        """``go <direction>`` - move between rooms, unlocking doors as needed."""
        if not argument:
            self.emit("Go which way? Try: north, south, east, west.")
            return
        direction = _resolve_direction(argument.split()[0])
        if direction is None:
            self.emit(f"You can't go '{argument}'.")
            return
        room = self.current_room
        if direction not in room.exits:
            self.emit(f"There is no way {direction} from the {room.name}.")
            return
        if not self._attempt_unlock(room, direction):
            return
        self.state.current_room_id = room.exits[direction]
        self.state.visited_rooms.add(self.state.current_room_id)
        self.emit(f"You head {direction}.")
        self.describe_room()

    def _cmd_take(self, argument: str) -> None:
        """``take <item>`` - pick an item up from the current room."""
        if not argument:
            self.emit("Take what?")
            return
        item = self._find_item(argument, self._room_items())
        if item is None:
            self.emit(f"You don't see {argument} here.")
            return
        if not item.portable:
            self.emit(f"The {item.name} is fixed in place; it cannot be carried.")
            return
        self.current_room.items.remove(item.item_id)
        self.state.add_item(item.item_id)
        self.emit(f"You take the {item.name}.")
        if item.on_take is not None:
            item.on_take(self)

    def _cmd_drop(self, argument: str) -> None:
        """``drop <item>`` - leave a carried item in the current room."""
        if not argument:
            self.emit("Drop what?")
            return
        item = self._find_item(argument, self._carried_items())
        if item is None:
            self.emit("You are not carrying that.")
            return
        self.state.remove_item(item.item_id)
        self.current_room.items.append(item.item_id)
        self.emit(f"You drop the {item.name}.")
        if item.on_drop is not None:
            item.on_drop(self)

    def _cmd_inventory(self, _argument: str) -> None:
        """``inventory`` - list everything the player is carrying."""
        carried = self._carried_items()
        if not carried:
            self.emit("You are carrying nothing of interest.")
            return
        lines = ["You are carrying:"]
        lines.extend(f"  - {item.name}" for item in carried)
        self.emit("\n".join(lines))

    def _cmd_use(self, argument: str) -> None:
        """``use <item>`` - trigger an item's effect."""
        if not argument:
            self.emit("Use what?")
            return
        item = self._find_item(argument, self._available_items())
        if item is None:
            self.emit(f"You can't find any way to use '{argument}' here.")
            return
        if item.on_use is None:
            self.emit(f"You can't think of any use for the {item.name} right now.")
            return
        item.on_use(self)

    def _cmd_help(self, _argument: str) -> None:
        """``help`` - print the list of available commands."""
        self.emit(HELP_TEXT)

    def _cmd_history(self, _argument: str) -> None:
        """``history`` - print the last ten recorded events."""
        entries = self.state.recent(self.HISTORY_LENGTH)
        if not entries:
            self.emit("Nothing has happened yet.")
            return
        first_index = len(self.state.history) - len(entries) + 1
        word = "event" if len(entries) == 1 else "events"
        lines = [f"Your last {len(entries)} {word}:"]
        lines.extend(
            f"{first_index + offset:>3}. {' '.join(entry.split())}"
            for offset, entry in enumerate(entries)
        )
        self.emit("\n".join(lines))

    def _cmd_quit(self, _argument: str) -> None:
        """``quit`` - say goodbye and end the game gracefully."""
        self.state.set_flag("quit", True)
        self._running = False
        if self._on_quit is not None:
            self._on_quit(self)
        self.emit(GOODBYE)


# --------------------------------------------------------------------------- #
# The Small Dungeon: item effects
# --------------------------------------------------------------------------- #

def _use_rusted_key(engine: GameEngine) -> None:
    """The key only fits the Armory's north door; elsewhere it does nothing."""
    room = engine.current_room
    door = room.locked_doors.get("north")
    if door is not None and door.is_locked and door.required_item_id == "rusted_key":
        engine.unlock_door(room.room_id, "north")
    else:
        engine.emit(
            "You turn the rusted key in the air with a squeak. Nothing here fits it."
        )


def _pull_lever(engine: GameEngine) -> None:
    """Pull the Library's lever: the bookshelf slides and the west passage opens."""
    room = engine.current_room
    if room.room_id != "library":
        engine.emit("There is nothing here to pull.")
        return
    if engine.state.get_flag("secret_passage_open"):
        engine.emit(
            "The lever is already down. The passage behind the bookshelf gapes open."
        )
        return
    engine.state.set_flag("secret_passage_open", True)
    engine.unlock_door("library", "west")
    engine.emit(
        "You grip the cold iron lever and heave. Gears groan somewhere inside the "
        "wall, and the great bookshelf grinds sideways, exhaling a breath of cold, "
        "dry air. A narrow passage has opened to the west."
    )


def _light_torch(engine: GameEngine) -> None:
    """Fired when the torch is picked up: the Armory gains flickering light."""
    engine.state.set_flag("armory_lit", True)
    engine.emit(
        "You scrape the torch-head along a rusted rack. It catches with a soft "
        "*whump* and a guttering blue flame. Flickering light crawls across the "
        "armour stands."
    )


def _wave_torch(engine: GameEngine) -> None:
    """Wave the torch for atmosphere."""
    engine.emit(
        "You wave the torch. Flickering light dances over the rusted steel and "
        "every shadow retreats a step."
    )


def _flip_coin(engine: GameEngine) -> None:
    """Flip the golden coin. Purely cosmetic, entirely unsettling."""
    engine.emit(
        "You flip the golden coin. It rings once, beautifully, and lands showing "
        "the profile of a king who is definitely not looking at you. It is warm. "
        "You put it away, unsettled and slightly richer."
    )


def _read_inscription(engine: GameEngine) -> None:
    """Trace the riddle carved into the Treasure Room wall."""
    engine.emit(
        "You run your fingers across the cut letters. They are cold, and they are "
        "patient:\n\n"
        "    'I have a heart of iron and a throat of stone.\n"
        "     I speak only to those who bring a key.\n"
        "     What am I?'\n\n"
        "Somewhere in this dungeon, a locked door seems to listen."
    )


def _read_the_scroll(engine: GameEngine) -> None:
    """Reveal the secret ending and flag the game as won."""
    engine.state.set_flag("won", True)
    stats = (
        f"Rooms explored: {len(engine.state.visited_rooms)}   "
        f"Items carried: {len(engine.state.inventory)}"
    )
    body = f"{VICTORY_EPILOGUE.strip()}\n\n***  YOU HAVE FOUND THE SECRET ENDING  ***\n\n{stats}"
    engine.emit(framed(body, width=68, border="*"))
    engine.emit("The dungeon is still open. Wander on, or type 'quit' when you are done.")


def _farewell(engine: GameEngine) -> None:
    """Print a short closing summary when the player leaves."""
    treasures = len(engine.state.inventory)
    ending = "secret ending found" if engine.state.get_flag("won") else "secret still unread"
    engine.emit(
        f"You leave with {treasures} item(s) in your pockets, and the "
        f"{ending}."
    )


# --------------------------------------------------------------------------- #
# The Small Dungeon: dynamic descriptions
# --------------------------------------------------------------------------- #

def _library_description(state: GameState) -> str:
    """The Library changes once the bookshelf has been dragged aside."""
    if state.get_flag("secret_passage_open"):
        return (
            "Towering shelves lean under the weight of mouldering tomes. The great "
            "bookshelf has grinded aside, baring a narrow passage west into cool, "
            "dry darkness. Dust still hangs in the shape of where it used to be."
        )
    return (
        "Towering shelves lean under the weight of mouldering tomes. A great "
        "bookshelf stands before the southern arch; you can still shoulder past it "
        "into the Entrance Hall, but the wall behind it looks suspiciously "
        "seamless. A brass lever is set into the floor beside the shelves."
    )


def _armory_description(state: GameState) -> str:
    """The Armory is pitch dark until the player carries a lit torch."""
    base = (
        "Racks of rusted halberds and empty armour stands line this room. It is "
        "dim and close, and the shadows between the stands seem to breathe. A heavy "
        "door to the north is banded with iron and locked fast."
    )
    if state.get_flag("armory_lit"):
        return (
            base
            + " Your torch throws flickering light across the steel, and the "
            "shadows shrink back into the corners."
        )
    return base


def _secret_chamber_description(state: GameState) -> str:
    """The Secret Chamber feels lighter once the scroll has been read."""
    base = (
        "A cramped round room of blue stone, older than the dungeon above it. A "
        "pedestal holds a scroll case of tarnished silver. The air is very still, "
        "and very old."
    )
    if state.get_flag("won"):
        return (
            base
            + " The scroll-case is empty now, and the room feels lighter, as though "
            "it had been waiting for exactly this."
        )
    return base


# --------------------------------------------------------------------------- #
# The Small Dungeon: assembly
# --------------------------------------------------------------------------- #

def build_small_dungeon(output: TextIO = sys.stdout) -> GameEngine:
    """Assemble the 'Small Dungeon' world and return a ready-to-run engine.

    Args:
        output: Stream the engine should write to.

    Returns:
        A :class:`GameEngine` positioned in the Entrance Hall.
    """
    items: Dict[str, Item] = {
        "rusted_key": Item(
            item_id="rusted_key",
            name="rusted key",
            description=(
                "A heavy iron key, orange with rust and worn to soft edges. The "
                "teeth are old but the bow is strong enough to turn. It smells of "
                "the Armory."
            ),
            aliases=("key", "iron key"),
            on_use=_use_rusted_key,
        ),
        "lever": Item(
            item_id="lever",
            name="brass lever",
            description=(
                "A short brass lever set into a floor socket, stiff with centuries "
                "of grime. It is built to be pulled, and it very much wants to be."
            ),
            aliases=("lever", "handle", "switch"),
            on_use=_pull_lever,
        ),
        "torch": Item(
            item_id="torch",
            name="oil-soaked torch",
            description=(
                "A stub of a torch, thickly soaked in oil. It has waited here, dry "
                "and patient, for someone to carry it into the dark."
            ),
            aliases=("torch", "flame", "light"),
            on_take=_light_torch,
            on_use=_wave_torch,
        ),
        "golden_coin": Item(
            item_id="golden_coin",
            name="golden coin",
            description=(
                "A gold coin stamped with the profile of a king nobody remembers. "
                "One side reads PLUS ULTRA; the other reads 'not legal tender, but "
                "lovely'. It is warm, which is worrying."
            ),
            aliases=("coin", "gold"),
            on_use=_flip_coin,
        ),
        "inscription": Item(
            item_id="inscription",
            name="riddle inscription",
            description=(
                "Letters cut deep into the stone, worn but legible. They ask a "
                "question, and the question is about a door."
            ),
            aliases=("inscription", "riddle", "letters", "carving"),
            portable=False,
            on_use=_read_inscription,
        ),
        "ancient_scroll": Item(
            item_id="ancient_scroll",
            name="ancient scroll",
            description=(
                "A scroll of pale skin sealed with black wax and bound in a thread "
                "of silver. The words inside are waiting, and they have been "
                "waiting a very long time. Try 'use scroll'."
            ),
            aliases=("scroll", "parchment", "document"),
            on_use=_read_the_scroll,
        ),
    }

    rooms: Dict[str, Room] = {
        "entrance_hall": Room(
            room_id="entrance_hall",
            name="Entrance Hall",
            description=(
                "You stand in a vaulted hall of cracked flagstones. A rusted key "
                "lies on the floor by the threshold, half-buried in grit. Cold air "
                "seeps up from the south; drier, older air drifts in from the north "
                "and the east."
            ),
            exits={"north": "library", "east": "armory", "south": "garden"},
            items=["rusted_key"],
        ),
        "library": Room(
            room_id="library",
            name="Library",
            description=(
                "Towering shelves lean under the weight of mouldering tomes. A great "
                "bookshelf stands before the southern arch; you can still shoulder "
                "past it into the Entrance Hall, but the wall behind it looks "
                "suspiciously seamless."
            ),
            description_provider=_library_description,
            exits={"south": "entrance_hall", "west": "secret_chamber"},
            items=["lever"],
            locked_doors={
                "west": LockedDoor(
                    direction="west",
                    required_flag="secret_passage_open",
                    locked_message=(
                        "The wall west of the shelves is solid stone - or an "
                        "extremely convincing bookshelf. Something in this room "
                        "might move it."
                    ),
                    unlock_message="The bookshelf stands aside; the passage west is open.",
                ),
            },
        ),
        "armory": Room(
            room_id="armory",
            name="Armory",
            description=(
                "Racks of rusted halberds and empty armour stands line this room. "
                "It is dim and close, and the shadows between the stands seem to "
                "breathe. A heavy door to the north is banded with iron and locked fast."
            ),
            description_provider=_armory_description,
            exits={"west": "entrance_hall", "north": "treasure_room"},
            items=["torch"],
            locked_doors={
                "north": LockedDoor(
                    direction="north",
                    required_item_id="rusted_key",
                    locked_message=(
                        "The iron-bound door to the north is locked fast. The "
                        "keyhole is rusted but very real - you need a key."
                    ),
                    unlock_message=(
                        "You slide the {item} into the keyhole. It grinds, catches, "
                        "turns - and the lock sighs open."
                    ),
                ),
            },
        ),
        "treasure_room": Room(
            room_id="treasure_room",
            name="Treasure Room",
            description=(
                "A small, dry chamber that smells of cedar and old money. Everything "
                "here was either abandoned in a hurry or forgotten on purpose. An "
                "inscription is carved into the far wall."
            ),
            exits={"south": "armory"},
            items=["golden_coin", "inscription"],
        ),
        "secret_chamber": Room(
            room_id="secret_chamber",
            name="Secret Chamber",
            description=(
                "A cramped round room of blue stone, older than the dungeon above "
                "it. A pedestal holds a scroll case of tarnished silver."
            ),
            description_provider=_secret_chamber_description,
            exits={"east": "library"},
            items=["ancient_scroll"],
        ),
        "garden": Room(
            room_id="garden",
            name="Garden",
            description=(
                "A square of sky you were not expecting. Grass pushes up between "
                "the flagstones and a dry fountain murmurs to itself beneath a "
                "broken gutter. Everything here is calm. You've found peace."
            ),
            exits={"north": "entrance_hall"},
        ),
    }

    state = GameState(current_room_id="entrance_hall")
    return GameEngine(rooms, items, state, output=output, on_quit=_farewell)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def main() -> int:
    """Build the dungeon, print the banner and run the game loop.

    Returns:
        A process exit code.
    """
    engine = build_small_dungeon()
    engine.show_banner()
    return engine.run()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:  # pragma: no cover - defensive
        print(f"\n{GOODBYE}")
        sys.exit(0)
