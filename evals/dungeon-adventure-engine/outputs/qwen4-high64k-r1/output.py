#!/usr/bin/env python3
"""
tinyquest.py -- a small, dependency-free text adventure engine.

The module is organised in four layers:

* :class:`Item`, :class:`Door` and :class:`Room` -- the *world model*.
* :class:`GameState` -- everything that is true about the current playthrough.
* :class:`GameEngine` -- input parsing, command dispatch and output.
* :func:`build_dungeon` / :func:`main` -- the concrete world and entry point.

There is no global mutable state: every piece of mutable data lives on a
:class:`GameState` owned by a :class:`GameEngine`.

Run it with::

    python tinyquest.py
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple, Union

__all__ = [
    "Door",
    "GameEngine",
    "GameState",
    "Item",
    "Room",
    "build_dungeon",
    "main",
]

# --------------------------------------------------------------------------- #
# Type aliases
# --------------------------------------------------------------------------- #

#: Signature of an item's "use" effect. The engine is passed in so that the
#: effect may read/modify game state and emit output.
ItemEffect = Callable[["GameEngine"], None]

#: Signature of a callback fired when an item is picked up.
TakeEffect = Callable[["GameEngine"], None]

#: Signature of a callback fired when the player enters a room.
EnterEffect = Callable[["GameEngine"], None]

#: Signature of a dynamic room description.
RoomDescription = Callable[["GameState"], str]

# --------------------------------------------------------------------------- #
# Presentation constants (immutable)
# --------------------------------------------------------------------------- #

SEPARATOR_WIDTH: int = 62
SEPARATOR: str = "-" * SEPARATOR_WIDTH
MAX_HISTORY_SHOWN: int = 10

GOODBYE: str = "Thanks for playing. The dungeon keeps its secrets. Goodbye!"
GOODBYE_VICTORY: str = (
    "You leave carrying a scroll, a coin and a secret. Goodbye, cartographer."
)

HELP_LINES: Tuple[str, ...] = (
    "look                 describe the room you are standing in",
    "look at <item>       examine something (synonyms: x, examine, inspect)",
    "go <direction>       travel north/south/east/west (or just: n, s, e, w)",
    "take <item>          pick something up (synonyms: get, grab, 'take all')",
    "drop <item>          leave something behind (synonyms: put, discard)",
    "inventory            list what you are carrying (synonyms: i, inv)",
    "use <item>           use, pull, read, open or light an item",
    "history              show the last 10 events",
    "help                 show this list",
    "quit                 leave the dungeon (synonyms: q, exit)",
)

# --------------------------------------------------------------------------- #
# Input vocabulary (immutable)
# --------------------------------------------------------------------------- #

#: Maps every accepted spelling of a direction onto its canonical name.
DIRECTION_ALIASES: Mapping[str, str] = MappingProxyType(
    {
        "n": "north",
        "north": "north",
        "s": "south",
        "south": "south",
        "e": "east",
        "east": "east",
        "w": "west",
        "west": "west",
    }
)

#: Maps command synonyms and abbreviations onto canonical command names.
COMMAND_ALIASES: Mapping[str, str] = MappingProxyType(
    {
        # look
        "look": "look",
        "l": "look",
        "look_around": "look",
        # look at
        "examine": "look_at",
        "x": "look_at",
        "inspect": "look_at",
        "check": "look_at",
        "study": "look_at",
        # go
        "go": "go",
        "move": "go",
        "walk": "go",
        "head": "go",
        "travel": "go",
        "enter": "go",
        # take
        "take": "take",
        "get": "take",
        "grab": "take",
        "pick": "take",
        "collect": "take",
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
        # use
        "use": "use",
        "pull": "use",
        "push": "use",
        "open": "use",
        "read": "use",
        "light": "use",
        "turn": "use",
        "activate": "use",
        # meta
        "help": "help",
        "?": "help",
        "commands": "help",
        "history": "history",
        "log": "history",
        "quit": "quit",
        "q": "quit",
        "exit": "quit",
        "bye": "quit",
    }
)

#: Commands that may be reached by typing a prefix ("inv" -> "inventory").
#: Multi-word canonical names such as "look_at" are deliberately excluded so
#: that "lo" resolves to "look" instead of raising an ambiguity error.
PREFIXABLE_COMMANDS: Tuple[str, ...] = (
    "look",
    "go",
    "take",
    "drop",
    "inventory",
    "use",
    "help",
    "history",
    "quit",
)

#: Words that may be freely dropped from a player's phrase.
FILLER_WORDS: FrozenSetWords = frozenset(  # type: ignore[name-defined]  # noqa: F821
    {"the", "a", "an", "at", "to", "of", "some", "up", "on", "off", "my"}
) if False else frozenset(
    {"the", "a", "an", "at", "to", "of", "some", "up", "on", "off", "my"}
)

# --------------------------------------------------------------------------- #
# Small presentation helpers
# --------------------------------------------------------------------------- #


def _frame(text: str, width: int = SEPARATOR_WIDTH) -> str:
    """Return *text* centred inside an ASCII ``| ... |`` frame of *width*."""
    inner = max(0, width - 4)
    text = text[:inner]
    padding = inner - len(text)
    left = padding // 2
    return "|" + " " + " " * left + text + " " * (padding - left) + " " + "|"


def render_banner(title: str, subtitle: str, width: int = SEPARATOR_WIDTH) -> str:
    """Return a framed ASCII banner for the given *title* and *subtitle*."""
    art: Tuple[str, ...] = (
        "###    #   #  #   #   ###   #####   ###   #   #",
        "#  #   #   #  ##  #  #      #       #   # ##  #",
        "#   #  #   #  # # #  #  ##  ###     #   # # # #",
        "#  #   #   #  #  ##  #   #  #       #   # #  ##",
        "###    ###   #   #    ###   #####    ###  #   #",
    )
    border = "+" + "=" * (width - 2) + "+"
    lines: List[str] = [border, ""]
    lines.extend(_frame(row, width) for row in art)
    lines.extend(("", _frame(title, width), _frame(subtitle, width), "", border))
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# World model
# --------------------------------------------------------------------------- #


@dataclass
class Item:
    """A tangible object that lives in a room or in the player's inventory."""

    item_id: str
    name: str
    description: str
    portable: bool = True
    #: Optional effect invoked by the ``use`` command.
    on_use: Optional[ItemEffect] = None
    #: Optional effect invoked when the player picks the item up.
    on_take: Optional[TakeEffect] = None

    def describe(self) -> str:
        """Return the item's description as a display-ready string."""
        return self.description

    def use(self, engine: "GameEngine") -> None:
        """Run the item's ``on_use`` effect, or describe it when it has none."""
        if self.on_use is None:
            engine.narrate(f"You study the {self.name}.")
            engine.say(self.describe())
            return
        self.on_use(engine)


@dataclass
class Door:
    """An exit between two rooms, optionally locked and/or hidden."""

    direction: str
    target: str
    locked: bool = True
    #: Item id that auto-unlocks this door when the player carries it.
    required_item: Optional[str] = None
    locked_message: str = "It is locked."
    unlock_message: str = "The door opens."
    #: When true the door does not appear in the exit list while it is locked.
    hidden_while_locked: bool = False

    def unlock(self) -> None:
        """Unlock the door, making its exit visible and passable."""
        self.locked = False

    def is_visible(self) -> bool:
        """Return true unless the door is both locked and marked as hidden."""
        return not (self.locked and self.hidden_while_locked)


@dataclass
class Room:
    """A location in the world."""

    room_id: str
    name: str
    #: Either a static string or a callable taking the :class:`GameState`.
    description: Union[str, RoomDescription]
    exits: Dict[str, str] = field(default_factory=dict)
    items: List[str] = field(default_factory=list)
    doors: Dict[str, Door] = field(default_factory=dict)
    on_enter: Optional[EnterEffect] = None

    def get_description(self, state: "GameState") -> str:
        """Return the room description, resolving dynamic descriptions."""
        if callable(self.description):
            return self.description(state)
        return self.description

    def visible_items(self, engine: "GameEngine") -> List[Item]:
        """Return the items currently lying in this room, in authored order."""
        return [engine.items[item_id] for item_id in self.items if item_id in engine.items]

    def exit_list(self) -> List[str]:
        """Return the player-visible exits, e.g. ``['north', 'west (locked)']``."""
        visible: List[str] = []
        for direction in self.exits:
            door = self.doors.get(direction)
            if door is not None and not door.is_visible():
                continue
            if door is not None and door.locked:
                visible.append(f"{direction} (locked)")
            else:
                visible.append(direction)
        return visible


# --------------------------------------------------------------------------- #
# Game state
# --------------------------------------------------------------------------- #


class GameState:
    """Everything that is true about the current playthrough."""

    def __init__(self, start_room: str) -> None:
        """Create a fresh state with the player standing in *start_room*."""
        self.current_room: str = start_room
        self.inventory: List[str] = []
        self.visited_rooms: Set[str] = set()
        self.flags: Dict[str, bool] = {}
        self.history: List[str] = []

    # -- flags -------------------------------------------------------------

    def set_flag(self, flag: str, value: bool = True) -> None:
        """Set a boolean story *flag*."""
        self.flags[flag] = value

    def has_flag(self, flag: str) -> bool:
        """Return the value of *flag* (false when unset)."""
        return bool(self.flags.get(flag, False))

    # -- inventory ---------------------------------------------------------

    def add_item(self, item_id: str) -> None:
        """Add *item_id* to the inventory (idempotent)."""
        if item_id not in self.inventory:
            self.inventory.append(item_id)

    def remove_item(self, item_id: str) -> None:
        """Remove *item_id* from the inventory if present."""
        if item_id in self.inventory:
            self.inventory.remove(item_id)

    def has_item(self, item_id: str) -> bool:
        """Return true if the player is carrying *item_id*."""
        return item_id in self.inventory

    # -- rooms -------------------------------------------------------------

    def mark_visited(self, room_id: str) -> None:
        """Record that the player has been to *room_id*."""
        self.visited_rooms.add(room_id)

    def has_visited(self, room_id: str) -> bool:
        """Return true if the player has already been to *room_id*."""
        return room_id in self.visited_rooms

    # -- history -----------------------------------------------------------

    def record(self, message: str) -> None:
        """Append a message/event to the game history."""
        self.history.append(message)

    def recent_history(self, count: int = MAX_HISTORY_SHOWN) -> List[str]:
        """Return the last *count* history entries (all of them if fewer)."""
        if count <= 0:
            return list(self.history)
        return self.history[-count:]


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #


class GameEngine:
    """Parses player input, routes commands, updates state and prints output."""

    PROMPT: str = "> "

    def __init__(
        self,
        rooms: Dict[str, Room],
        items: Dict[str, Item],
        state: GameState,
        title: str = "Untitled Dungeon",
    ) -> None:
        """Bind a world (*rooms* and *items*) to a mutable :class:`GameState`."""
        self.rooms: Dict[str, Room] = rooms
        self.items: Dict[str, Item] = items
        self.state: GameState = state
        self.title: str = title
        self.running: bool = False
        # Command table: canonical name -> handler taking the argument tokens.
        self._handlers: Dict[str, Callable[[List[str]], None]] = {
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

    # -- public API -------------------------------------------------------- #

    def validate(self) -> List[str]:
        """Return a list of consistency problems found in the world data."""
        problems: List[str] = []
        if self.state.current_room not in self.rooms:
            problems.append(f"start room '{self.state.current_room}' does not exist")
        for room_id, room in self.rooms.items():
            for direction, target in room.exits.items():
                if target not in self.rooms:
                    problems.append(f"{room_id}: exit '{direction}' -> missing room '{target}'")
                door = room.doors.get(direction)
                if door is not None and door.target != target:
                    problems.append(f"{room_id}/{direction}: door target mismatch")
                if door is not None and door.required_item and door.required_item not in self.items:
                    problems.append(f"{room_id}/{direction}: unknown key item '{door.required_item}'")
            for direction, door in room.doors.items():
                if direction not in room.exits:
                    problems.append(f"{room_id}: door '{direction}' has no matching exit")
            for item_id in room.items:
                if item_id not in self.items:
                    problems.append(f"{room_id}: unknown item '{item_id}'")
        for item_id in self.state.inventory:
            if item_id not in self.items:
                problems.append(f"inventory: unknown item '{item_id}'")
        return problems

    def run(self) -> None:
        """Run the read-eval-print loop until the player quits or disconnects."""
        self.running = True
        self.describe_room(self.state.current_room)
        self.say("Type 'help' for a list of commands, 'quit' to leave.")
        while self.running:
            try:
                raw = input(self.PROMPT)
            except (EOFError, KeyboardInterrupt):
                self.say("")
                self.say(GOODBYE_VICTORY if self.state.has_flag("won") else GOODBYE)
                break
            self.handle_input(raw)
        else:  # pragma: no cover - the loop always exits via break/flag
            self.say(GOODBYE)

    def handle_input(self, raw: str) -> None:
        """Parse and execute a single line of player input."""
        text = " ".join(raw.lower().split())
        if not text:
            return
        self.rule()
        self.state.record(f"> {text}")

        tokens = text.split()
        verb, args = tokens[0], tokens[1:]

        # A bare direction ("north", "n") is a move command.
        direction = DIRECTION_ALIASES.get(verb)
        if direction is not None:
            self._cmd_go([direction])
            return

        command, error = self._resolve_command(verb)
        if command is None:
            self.narrate(error)
            return
        self._handlers[command](args)

    # -- output helpers ---------------------------------------------------- #

    def say(self, text: str) -> None:
        """Print *text* without recording it in the history."""
        print(text)

    def narrate(self, text: str) -> None:
        """Print *text* and append it to the game history."""
        self.say(text)
        self.state.record(text)

    def rule(self) -> None:
        """Print the separator line that delimits each turn."""
        self.say(SEPARATOR)

    # -- world helpers ----------------------------------------------------- #

    def current_room(self) -> Room:
        """Return the room the player is standing in."""
        return self.rooms[self.state.current_room]

    def _carried_items(self) -> List[Item]:
        """Return the items in the player's inventory."""
        return [self.items[item_id] for item_id in self.state.inventory if item_id in self.items]

    def describe_room(self, room_id: Optional[str] = None) -> None:
        """Print the name, description, contents and exits of a room."""
        room = self.rooms[room_id if room_id is not None else self.state.current_room]
        self.say(f"== {room.name} ==")
        self.say(room.get_description(self.state))
        items = room.visible_items(self)
        if items:
            self.say("You can see: " + ", ".join(item.name for item in items))
        else:
            self.say("You can see nothing of interest.")
        exits = room.exit_list()
        self.say("Exits: " + (", ".join(exits) if exits else "none"))

    # -- parsing helpers --------------------------------------------------- #

    @staticmethod
    def _clean_phrase(text: str) -> str:
        """Lower-case *text*, strip punctuation and drop filler words."""
        words = [word.strip(".,!?;:") for word in text.lower().split()]
        return " ".join(word for word in words if word and word not in FILLER_WORDS)

    def _resolve_command(self, verb: str) -> Tuple[Optional[str], str]:
        """Map a raw verb onto a canonical command.

        Returns a ``(command, error_message)`` tuple; exactly one element is
        meaningful depending on the outcome.
        """
        cleaned = verb.strip(".,!?;:")
        if not cleaned:
            return None, "Say that again?"
        if cleaned in COMMAND_ALIASES:
            return COMMAND_ALIASES[cleaned], ""

        matches = [name for name in PREFIXABLE_COMMANDS if name.startswith(cleaned)]
        if len(matches) == 1:
            return matches[0], ""
        if len(matches) > 1:
            return None, f"Ambiguous command '{cleaned}'. Did you mean {' or '.join(matches)}?"
        return None, f"Unknown command '{cleaned}'. Type HELP for a list of commands."

    @staticmethod
    def _score_item(phrase: str, item: Item) -> Optional[int]:
        """Return a match score for *phrase* against *item*, or None."""
        name = item.name.lower()
        if phrase == item.item_id.lower() or phrase == name:
            return 0
        if name.startswith(phrase):
            return 1
        if phrase in name:
            return 2
        phrase_tokens = phrase.split()
        name_tokens = name.split()
        if len(phrase_tokens) == len(name_tokens) and all(
            token.startswith(word) for token, word in zip(phrase_tokens, name_tokens)
        ):
            return 3
        return None

    def _match_items(self, phrase: str, pool: Sequence[Item]) -> List[Item]:
        """Return the items in *pool* that best match *phrase*."""
        cleaned = self._clean_phrase(phrase)
        if len(cleaned) < 2:
            return []
        scored: List[Tuple[int, int, Item]] = []
        for index, item in enumerate(pool):
            score = self._score_item(cleaned, item)
            if score is not None:
                scored.append((score, index, item))
        if not scored:
            return []
        best = min(score for score, _, _ in scored)
        return [item for score, _, item in sorted(scored, key=lambda entry: entry[:2]) if score == best]

    def _report_ambiguity(self, matches: Sequence[Item]) -> None:
        """Tell the player that their phrase matched several items."""
        self.narrate("Which one did you mean? " + "; ".join(item.name for item in matches))

    # -- commands ---------------------------------------------------------- #

    def _cmd_look(self, args: List[str]) -> None:
        """``look`` -- describe the current room (and its contents)."""
        if args:  # "look key" behaves like "look at key"
            self._cmd_look_at(args)
            return
        self.describe_room(self.state.current_room)

    def _cmd_look_at(self, args: List[str]) -> None:
        """``look at <item>`` -- describe a nearby or carried item."""
        phrase = self._clean_phrase(" ".join(args))
        if not phrase:
            self._cmd_look([])
            return
        pool: List[Item] = list(self.current_room().visible_items(self)) + self._carried_items()
        matches = self._match_items(phrase, pool)
        if not matches:
            self.narrate(f"You see no '{phrase}' here.")
            return
        if len(matches) > 1:
            self._report_ambiguity(matches)
            return
        item = matches[0]
        self.narrate(f"You look at the {item.name}.")
        self.say(item.describe())

    def _cmd_go(self, args: List[str]) -> None:
        """``go <direction>`` -- move through an exit, unlocking if needed."""
        if not args:
            self.narrate("Go where? Try 'go north'.")
            return
        direction = DIRECTION_ALIASES.get(args[0])
        if direction is None:
            self.narrate(
                f"'{args[0]}' is not a direction. Available: "
                + ", ".join(sorted(set(DIRECTION_ALIASES.values())))
            )
            return
        room = self.current_room()
        target = room.exits.get(direction)
        if target is None:
            self.narrate("There is no passage that way.")
            return

        door = room.doors.get(direction)
        if door is not None and door.locked:
            required = door.required_item
            # The key is auto-used when the player is carrying it.
            if required is not None and self.state.has_item(required):
                door.unlock()
                self.narrate(door.unlock_message)
            else:
                self.narrate(door.locked_message)
                return

        self._enter(target, direction)

    def _cmd_take(self, args: List[str]) -> None:
        """``take <item>`` -- pick up an item lying in the current room."""
        phrase = self._clean_phrase(" ".join(args))
        if not phrase:
            self.narrate("Take what? (Try 'take all'.)")
            return
        if phrase in {"all", "everything"}:
            self._cmd_take_all()
            return

        room = self.current_room()
        matches = self._match_items(phrase, room.visible_items(self))
        if not matches:
            if self._match_items(phrase, self._carried_items()):
                self.narrate("You are already carrying that.")
            else:
                self.narrate(f"You don't see '{phrase}' here.")
            return
        if len(matches) > 1:
            self._report_ambiguity(matches)
            return

        item = matches[0]
        if not item.portable:
            self.narrate(f"You can't carry the {item.name}.")
            return
        room.items.remove(item.item_id)
        self.state.add_item(item.item_id)
        self.narrate(f"You take the {item.name}.")
        if item.on_take is not None:
            item.on_take(self)

    def _cmd_take_all(self) -> None:
        """Pick up every portable item in the current room."""
        room = self.current_room()
        portable = [item for item in room.visible_items(self) if item.portable]
        if not portable:
            self.narrate("There is nothing here worth carrying.")
            return
        for item in portable:
            room.items.remove(item.item_id)
            self.state.add_item(item.item_id)
            self.narrate(f"You take the {item.name}.")
            if item.on_take is not None:
                item.on_take(self)

    def _cmd_drop(self, args: List[str]) -> None:
        """``drop <item>`` -- leave a carried item in the current room."""
        phrase = self._clean_phrase(" ".join(args))
        if not phrase:
            self.narrate("Drop what?")
            return
        matches = self._match_items(phrase, self._carried_items())
        if not matches:
            self.narrate("You are not carrying that.")
            return
        if len(matches) > 1:
            self._report_ambiguity(matches)
            return
        item = matches[0]
        self.state.remove_item(item.item_id)
        self.current_room().items.append(item.item_id)
        self.narrate(f"You drop the {item.name}.")

    def _cmd_inventory(self, args: List[str]) -> None:
        """``inventory`` -- list everything the player is carrying."""
        carried = self._carried_items()
        if not carried:
            self.narrate("You are carrying nothing.")
            return
        self.narrate("You are carrying:")
        for item in carried:
            self.say(f"  - {item.name}")

    def _cmd_use(self, args: List[str]) -> None:
        """``use <item>`` -- trigger an item's effect (or describe it)."""
        phrase = self._clean_phrase(" ".join(args))
        if not phrase:
            self.narrate("Use what?")
            return
        pool: List[Item] = self._carried_items() + list(self.current_room().visible_items(self))
        matches = self._match_items(phrase, pool)
        if not matches:
            self.narrate(f"You can't see any '{phrase}' to use.")
            return
        if len(matches) > 1:
            self._report_ambiguity(matches)
            return
        matches[0].use(self)

    def _cmd_help(self, args: List[str]) -> None:
        """``help`` -- print the command list."""
        self.narrate(f"{self.title} -- available commands (case-insensitive):")
        for line in HELP_LINES:
            self.say("  " + line)

    def _cmd_history(self, args: List[str]) -> None:
        """``history`` -- print the last ten recorded events."""
        entries = self.state.recent_history(MAX_HISTORY_SHOWN)
        if not entries:
            self.narrate("Nothing has happened yet.")
            return
        self.narrate(f"Last {len(entries)} event(s):")
        for entry in entries:
            self.say("  " + entry.replace("\n", "\n  "))

    def _cmd_quit(self, args: List[str]) -> None:
        """``quit`` -- end the game gracefully."""
        self.narrate("You step away from the screen, leaving the dungeon to its dust.")
        self.running = False

    # -- internal transitions ---------------------------------------------- #

    def _enter(self, room_id: str, direction: str) -> None:
        """Move the player into *room_id* and describe the result."""
        self.state.current_room = room_id
        first_visit = not self.state.has_visited(room_id)
        self.state.mark_visited(room_id)
        self.narrate(f"You head {direction}.")
        room = self.rooms[room_id]
        if room.on_enter is not None:
            room.on_enter(self)
        self.describe_room(room_id)
        if first_visit:
            self.state.record(f"[discovered {room.name}]")


# --------------------------------------------------------------------------- #
# Item effects for the Small Dungeon
# --------------------------------------------------------------------------- #


def _effect_use_lever(engine: "GameEngine") -> None:
    """Pull the library lever: the bookshelf swings open, revealing a passage."""
    if engine.state.current_room != "library":
        engine.narrate("You tug at the lever, but it belongs on the library wall. It does you no good out here.")
        return
    if engine.state.has_flag("bookshelf_moved"):
        engine.narrate("The bookshelf already stands open. The lever is spent.")
        return
    engine.state.set_flag("bookshelf_moved")
    engine.rooms["library"].doors["west"].unlock()
    engine.narrate(
        "You heave on the lever. With a grinding rumble the great bookshelf "
        "swings inward, revealing a narrow passage leading west."
    )


def _effect_take_torch(engine: "GameEngine") -> None:
    """Light the armory torch, changing the room's description."""
    engine.state.set_flag("torch_lit")
    engine.narrate("You strike the torch head along the wall and it bursts into flickering light.")


def _effect_use_key(engine: "GameEngine") -> None:
    """Use the rusted key on the armory's north door."""
    room = engine.current_room()
    door = room.doors.get("north")
    if room.room_id == "armory" and door is not None and door.locked:
        door.unlock()
        engine.narrate(door.unlock_message)
    else:
        engine.narrate("The rusted key fits no lock within reach.")


def _effect_flip_coin(engine: "GameEngine") -> None:
    """Flip the golden coin. Purely cosmetic, but very satisfying."""
    engine.narrate(
        "You flip the golden coin high into the air. It lands on its edge and "
        "stays there, because even money can't be bothered to make a decision "
        "in this dungeon."
    )


def _print_victory(engine: "GameEngine") -> None:
    """Print the secret-ending banner."""
    engine.say("*" * SEPARATOR_WIDTH)
    engine.say(_frame("V I C T O R Y", SEPARATOR_WIDTH))
    engine.say("*" * SEPARATOR_WIDTH)


SECRET_ENDING: str = (
    "The scroll reads:\n\n"
    "    To the one who came this far: the dungeon was never a test of strength.\n"
    "    There is no dragon, no curse, no crown. There is only a room full of\n"
    "    dust -- and someone willing to pull the lever.\n\n"
    "    Take the coin if you like it. Keep the key if you need it. But know\n"
    "    that the treasure you were sent to find was the curiosity that brought\n"
    "    you here, and that is the one thing no lock was ever built to keep.\n\n"
    "The words settle into you like sunlight through a garden wall."
)


def _effect_read_scroll(engine: "GameEngine") -> None:
    """Read the ancient scroll: this is the game's secret ending."""
    engine.narrate("You break the seal and unroll the ancient scroll. The ink is fresh; the parchment is a thousand years old.")
    _print_victory(engine)
    engine.narrate(SECRET_ENDING)
    if engine.state.has_flag("won"):
        engine.narrate("The scroll says the same thing every time. It is very sincere about it.")
    else:
        engine.state.set_flag("won")
        engine.narrate("Secret ending unlocked: 'The Cartographer's Secret'.")


# --------------------------------------------------------------------------- #
# Dynamic room descriptions
# --------------------------------------------------------------------------- #


def _library_description(state: "GameState") -> str:
    """The library changes once the bookshelf has been moved."""
    if state.has_flag("bookshelf_moved"):
        return (
            "The great bookshelf stands swung open against the wall, revealing "
            "a narrow passage west. Dust motes swirl in the lamplight and a "
            "thousand ruined spines wait to be read."
        )
    return (
        "Floor-to-ceiling shelves lean under the weight of ruined books. A "
        "dusty bookshelf dominates the west wall -- and something metal glints "
        "beneath it: a lever."
    )


def _armory_description(state: "GameState") -> str:
    """The armory is only bearable to look at once the torch is lit."""
    base = (
        "Racks of rusted pikes and shattered shields line the walls. A heavy "
        "iron door stands to the north, its lock long seized with age."
    )
    if state.has_flag("torch_lit"):
        return (
            base
            + " Your torch throws flickering light across the armour, and the "
            "shadows dance like nervous sentries."
        )
    return base + " Beyond arm's reach it is pitch black."


# --------------------------------------------------------------------------- #
# World construction
# --------------------------------------------------------------------------- #


def build_dungeon() -> GameEngine:
    """Build 'The Small Dungeon' and return a ready-to-run engine."""
    state = GameState(start_room="entrance")
    rooms: Dict[str, Room] = {}
    items: Dict[str, Item] = {}
    engine = GameEngine(rooms=rooms, items=items, state=state, title="The Small Dungeon")

    # -- items -------------------------------------------------------------
    items["rusted_key"] = Item(
        item_id="rusted_key",
        name="rusted key",
        description=(
            "A small iron key pitted with rust. Its bow is stamped with the "
            "mark of a keyhole inside a rose."
        ),
        on_use=_effect_use_key,
    )
    items["lever"] = Item(
        item_id="lever",
        name="lever",
        description=(
            "A short brass lever, stiff with age, mounted in a slot beneath "
            "the bookshelf. It looks like it wants to be pulled."
        ),
        on_use=_effect_use_lever,
    )
    items["torch"] = Item(
        item_id="torch",
        name="torch",
        description="A pitch-soaked torch with a frayed head. It will light with a scrape.",
        on_take=_effect_take_torch,
    )
    items["golden_coin"] = Item(
        item_id="golden_coin",
        name="golden coin",
        description=(
            "A fat golden coin stamped with the profile of a king nobody "
            "remembers. It is warm to the touch, which is worrying, because "
            "everything else in this dungeon is not."
        ),
        on_use=_effect_flip_coin,
    )
    items["ancient_scroll"] = Item(
        item_id="ancient_scroll",
        name="ancient scroll",
        description=(
            "A scroll of impossibly pale parchment, sealed with green wax. "
            "The seal is unbroken."
        ),
        on_use=_effect_read_scroll,
    )
    items["inscription"] = Item(
        item_id="inscription",
        name="riddle inscription",
        description=(
            "Carved into the stone above the hoard:\n\n"
            "    I have cities, but no houses.\n"
            "    I have mountains, but no trees.\n"
            "    I have water, but no fish.\n\n"
            "Someone has scratched a note underneath: 'the answer is a map -- "
            "though the only map you need is the one that leads west of the "
            "library.'"
        ),
        portable=False,
    )
    items["bookshelf"] = Item(
        item_id="bookshelf",
        name="dusty bookshelf",
        description=(
            "An oak bookshelf three times your height, crammed with books that "
            "crumble at a touch. It is bolted to the floor -- mostly."
        ),
        portable=False,
    )

    # -- doors -------------------------------------------------------------
    armory_north = Door(
        direction="north",
        target="treasure",
        locked=True,
        required_item="rusted_key",
        locked_message=(
            "The iron door is locked fast. A rusted key might turn its lock -- "
            "if you were carrying one."
        ),
        unlock_message="The rusted key groans in the lock, then turns. The iron door swings open.",
        hidden_while_locked=False,
    )
    library_west = Door(
        direction="west",
        target="secret",
        locked=True,
        locked_message="A bookshelf blocks the way.",
        unlock_message="",
        hidden_while_locked=True,
    )

    # -- rooms -------------------------------------------------------------
    rooms["entrance"] = Room(
        room_id="entrance",
        name="Entrance Hall",
        description=(
            "Cold air drifts up from cracks in the flagstones. Tapestries long "
            "since rotted to lint hang from iron hooks. Something metallic lies "
            "on the floor, half-hidden in the dust."
        ),
        exits={"north": "library", "east": "armory", "south": "garden"},
        items=["rusted_key"],
    )
    rooms["library"] = Room(
        room_id="library",
        name="Library",
        description=_library_description,
        exits={"south": "entrance", "west": "secret"},
        items=["lever", "bookshelf"],
        doors={"west": library_west},
    )
    rooms["armory"] = Room(
        room_id="armory",
        name="Armory",
        description=_armory_description,
        exits={"west": "entrance", "north": "treasure"},
        items=["torch"],
        doors={"north": armory_north},
    )
    rooms["treasure"] = Room(
        room_id="treasure",
        name="Treasure Room",
        description=(
            "Gold! Coins, goblets, a crown with too many teeth. A riddle is "
            "carved into the stone above the hoard, and the air tastes of "
            "victory and old copper."
        ),
        exits={"south": "armory"},
        items=["golden_coin", "inscription"],
        on_enter=lambda engine: engine.narrate("You step into a room that hurts to look at."),
    )
    rooms["secret"] = Room(
        room_id="secret",
        name="Secret Chamber",
        description=(
            "A circular chamber of black glass. On a pedestal at its centre "
            "rests an ancient scroll, sealed with green wax. The room is very, "
            "very quiet."
        ),
        exits={"east": "library"},
        items=["ancient_scroll"],
        on_enter=lambda engine: engine.narrate("The passage smells of cold stone and older secrets."),
    )
    rooms["garden"] = Room(
        room_id="garden",
        name="Garden",
        description=(
            "Moonlight floods a walled garden that should not exist beneath a "
            "dungeon. Moss, jasmine, a dry fountain. You've found peace."
        ),
        exits={"north": "entrance"},
    )

    problems = engine.validate()
    if problems:
        raise RuntimeError("invalid world data: " + "; ".join(problems))
    return engine


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main() -> int:
    """Instantiate the dungeon, print the banner and run the game loop."""
    try:
        engine = build_dungeon()
    except RuntimeError as exc:  # the world data itself is broken
        print(f"Fatal: the dungeon failed to load: {exc}", file=sys.stderr)
        return 1

    print(render_banner("THE SMALL DUNGEON", "a tiny text adventure in pure Python"))
    try:
        engine.run()
    except KeyboardInterrupt:  # pragma: no cover - handled inside run() too
        print()
        print(GOODBYE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
