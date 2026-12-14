#!/usr/bin/env python3
"""A small, self-contained text adventure engine.

This module implements a miniature "choose your own path" engine built only
with the Python standard library.  It is deliberately split into small,
independent pieces:

    * :class:`Item`        -- a thing the player can carry, look at or use.
    * :class:`Exit`        -- a directed connection between two rooms,
                              optionally locked behind an item or a flag.
    * :class:`Room`        -- a location with a description and some exits.
    * :class:`GameState`   -- all mutable player progress lives here.
    * :class:`GameEngine`  -- input parsing, command dispatch and output.
    * :class:`Dungeon`     -- the concrete world ("A Small Dungeon").

There is no global mutable state: every piece of progress is owned by a
``GameState`` instance which is passed around explicitly.

Run the game with::

    python adventure.py
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

#: Width of the horizontal rules printed around every command result.
SEPARATOR_WIDTH: int = 62

#: The rule printed between command results.
SEPARATOR: str = "-" * SEPARATOR_WIDTH

#: Number of history entries shown by the ``history`` command.
HISTORY_LIMIT: int = 10

#: Canonical verbs understood by the engine.
CANONICAL_COMMANDS: Tuple[str, ...] = (
    "look",
    "look_at",
    "go",
    "take",
    "drop",
    "inventory",
    "use",
    "help",
    "history",
    "quit",
)

#: Aliases (including abbreviations) mapped onto canonical verbs.
COMMAND_ALIASES: Dict[str, str] = {
    "look": "look",
    "l": "look",
    "examine": "look_at",
    "inspect": "look_at",
    "search": "look_at",
    "read": "look_at",
    "x": "look_at",
    "go": "go",
    "move": "go",
    "walk": "go",
    "travel": "go",
    "head": "go",
    "take": "take",
    "grab": "take",
    "get": "take",
    "pick": "take",
    "drop": "drop",
    "discard": "drop",
    "inventory": "inventory",
    "inv": "inventory",
    "i": "inventory",
    "use": "use",
    "pull": "use",
    "push": "use",
    "open": "use",
    "activate": "use",
    "help": "help",
    "?": "help",
    "history": "history",
    "hist": "history",
    "log": "history",
    "quit": "quit",
    "q": "quit",
    "exit": "quit",
}

#: Direction words mapped onto their canonical direction name.
DIRECTION_ALIASES: Dict[str, str] = {
    "north": "north",
    "n": "north",
    "south": "south",
    "s": "south",
    "east": "east",
    "e": "east",
    "west": "west",
    "w": "west",
    "up": "up",
    "u": "up",
    "down": "down",
    "d": "down",
}

#: Words ignored when matching item names ("take the rusty key" -> "rusty key").
STOP_WORDS: Tuple[str, ...] = ("the", "a", "an", "some", "my", "at", "to", "up")

#: Callback signature for item behaviours.
ItemCallback = Callable[["GameEngine", "GameState"], None]

#: A description is either static text or a function of the game state.
Description = Union[str, Callable[["GameState"], str]]


# --------------------------------------------------------------------------- #
# World model
# --------------------------------------------------------------------------- #


@dataclass
class Item:
    """A tangible object in the world.

    Attributes:
        item_id: Unique machine-readable identifier.
        name: Human readable name shown to the player.
        description: Static text, or a callable taking the current
            :class:`GameState` and returning the text to show.
        portable: Whether the item may be picked up.
        on_use: Optional callback invoked by the ``use`` command.
        on_take: Optional callback invoked when the item enters the inventory.
    """

    item_id: str
    name: str
    description: Description
    portable: bool = True
    on_use: Optional[ItemCallback] = None
    on_take: Optional[ItemCallback] = None

    def render_description(self, state: "GameState") -> str:
        """Return the item's description, resolving dynamic descriptions.

        Args:
            state: The current game state.

        Returns:
            The description text for this item.
        """
        if callable(self.description):
            return str(self.description(state))
        return self.description


@dataclass
class Exit:
    """A directional connection between two rooms.

    An exit may be locked.  Locks come in two flavours:

    * ``required_item`` -- an item id.  If the player carries that item the
      door is opened automatically when they try to walk through.
    * ``required_flag`` -- a state flag that must be ``True`` for the exit to
      be passable.  Used for doors opened by puzzles rather than keys.

    Attributes:
        direction: Canonical direction name ("north", "up", ...).
        target: Id of the destination room.
        required_item: Item id that unlocks the exit automatically.
        required_flag: Flag that must be set for the exit to be open.
        locked_message: Shown when the player cannot use the exit.
        unlock_message: Shown when a key opens the exit automatically.
    """

    direction: str
    target: str
    required_item: Optional[str] = None
    required_flag: Optional[str] = None
    locked_message: str = "The way is blocked."
    unlock_message: str = ""

    def is_locked(self, state: "GameState") -> bool:
        """Return ``True`` if the exit is currently impassable.

        Args:
            state: The current game state.

        Returns:
            Whether the exit is locked.
        """
        if self.required_flag is None:
            return False
        return not state.get_flag(self.required_flag)

    def label(self, state: "GameState") -> str:
        """Return a display label for the exit, marking locked ones.

        Args:
            state: The current game state.

        Returns:
            The direction, suffixed with ``(locked)`` when appropriate.
        """
        return f"{self.direction} (locked)" if self.is_locked(state) else self.direction


@dataclass
class Room:
    """A location in the dungeon.

    Attributes:
        room_id: Unique machine-readable identifier.
        name: Human readable room title.
        description: Static text or a callable of the game state.
        exits: Mapping of direction -> :class:`Exit`.
        items: Ids of items currently lying in the room.
    """

    room_id: str
    name: str
    description: Description
    exits: Dict[str, Exit] = field(default_factory=dict)
    items: List[str] = field(default_factory=list)

    def render_description(self, state: "GameState") -> str:
        """Return the room description, resolving dynamic descriptions.

        Args:
            state: The current game state.

        Returns:
            The description text for this room.
        """
        if callable(self.description):
            return str(self.description(state))
        return self.description

    def exit_labels(self, state: "GameState") -> str:
        """Return a comma separated list of the room's exits.

        Args:
            state: The current game state.

        Returns:
            A string such as ``"north, east, south"``.
        """
        if not self.exits:
            return "nowhere"
        ordered = [self.exits[d].label(state) for d in sorted(self.exits)]
        return ", ".join(ordered)


# --------------------------------------------------------------------------- #
# Game state
# --------------------------------------------------------------------------- #


class GameState:
    """All mutable progress of a playthrough.

    The state intentionally knows nothing about how commands are parsed or
    printed; it is a plain data bag with a few convenience accessors.
    """

    def __init__(self, start_room: str) -> None:
        """Initialise a fresh state.

        Args:
            start_room: Id of the room the player begins in.
        """
        self.current_room: str = start_room
        self.inventory: List[str] = []
        self.visited: Set[str] = {start_room}
        self.flags: Dict[str, bool] = {}
        self.history: List[str] = []

    # -- flags ------------------------------------------------------------- #

    def get_flag(self, name: str, default: bool = False) -> bool:
        """Return a boolean flag, or ``default`` when it is unset.

        Args:
            name: Flag name.
            default: Value returned when the flag has never been set.

        Returns:
            The flag value.
        """
        return bool(self.flags.get(name, default))

    def set_flag(self, name: str, value: bool = True) -> None:
        """Set a boolean flag.

        Args:
            name: Flag name.
            value: Value to store.
        """
        self.flags[name] = bool(value)

    # -- inventory --------------------------------------------------------- #

    def has_item(self, item_id: str) -> bool:
        """Return ``True`` if the player is carrying ``item_id``."""
        return item_id in self.inventory

    def add_item(self, item_id: str) -> None:
        """Add an item to the inventory (idempotent)."""
        if item_id not in self.inventory:
            self.inventory.append(item_id)

    def remove_item(self, item_id: str) -> bool:
        """Remove an item from the inventory.

        Returns:
            ``True`` if the item was present and removed.
        """
        if item_id in self.inventory:
            self.inventory.remove(item_id)
            return True
        return False

    # -- history ----------------------------------------------------------- #

    def record(self, message: str) -> None:
        """Append a message to the event log.

        Args:
            message: Text to record.
        """
        self.history.append(message)

    def recent_history(self, count: int = HISTORY_LIMIT) -> List[str]:
        """Return the last ``count`` recorded messages.

        Args:
            count: Maximum number of entries to return.

        Returns:
            A list of history entries, oldest first.
        """
        return self.history[-count:]


# --------------------------------------------------------------------------- #
# The world: "A Small Dungeon"
# --------------------------------------------------------------------------- #


class Dungeon:
    """Factory for the bundled mini-dungeon.

    The dungeon owns the item callbacks, which is why they live here rather
    than as free functions: the callbacks need access to the engine, and the
    engine needs the dungeon's rooms and items.
    """

    def __init__(self) -> None:
        """Create empty containers ready to be filled by :meth:`build`."""
        self.rooms: Dict[str, Room] = {}
        self.items: Dict[str, Item] = {}
        self.start_room: str = "entrance"

    def build(self) -> None:
        """Populate the item and room tables."""
        self._build_items()
        self._build_rooms()

    # -- items ------------------------------------------------------------- #

    def _build_items(self) -> None:
        """Create every item used by the dungeon."""
        self._add_item(
            Item(
                item_id="rusted_key",
                name="rusted key",
                description=(
                    "A small iron key, orange with rust. The teeth are worn but "
                    "somebody cut them with care long ago."
                ),
                on_use=self._use_rusted_key,
            )
        )
        self._add_item(
            Item(
                item_id="lever",
                name="lever",
                description=(
                    "A heavy iron lever set into a floor plate, caked in dust. "
                    "It is clearly connected to something large and heavy."
                ),
                on_use=self._use_lever,
            )
        )
        self._add_item(
            Item(
                item_id="torch",
                name="torch",
                description=(
                    "A pitch-soaked bundle wrapped in oilcloth. It still lights "
                    "if you strike it, which is more than can be said for you."
                ),
                on_take=self._take_torch,
            )
        )
        self._add_item(
            Item(
                item_id="golden_coin",
                name="golden coin",
                description=(
                    "A golden coin stamped with the profile of a king nobody "
                    "remembers. Worth a fortune, and about as useful as a "
                    "sandwich in a storm."
                ),
                on_use=self._use_golden_coin,
            )
        )
        self._add_item(
            Item(
                item_id="ancient_scroll",
                name="ancient scroll",
                description=(
                    "A scroll of vellum so old it whispers when unrolled. The "
                    "ink is the colour of dried blood."
                ),
                on_use=self._use_ancient_scroll,
            )
        )

    def _add_item(self, item: Item) -> None:
        """Register an item by id."""
        self.items[item.item_id] = item

    # -- item callbacks ---------------------------------------------------- #

    def _use_rusted_key(self, engine: "GameEngine", state: "GameState") -> None:
        """Use the rusted key: unlock the armory door if the player is there."""
        room = engine.current_room()
        exit_ = room.exits.get("north")
        if exit_ is not None and exit_.required_item == "rusted_key":
            if exit_.is_locked(state):
                state.set_flag("armory_north_open", True)
                engine.emit(exit_.unlock_message or "The key turns with a groan.")
            else:
                engine.emit("The door to the north is already standing open.")
        else:
            engine.emit("The rusted key fits nothing you can see from here.")

    def _use_lever(self, engine: "GameEngine", state: "GameState") -> None:
        """Pull the lever: only works in the library, opens the secret way."""
        if state.current_room != "library":
            engine.emit("You heave at the lever, but nothing here answers.")
            return
        if state.get_flag("library_lever_pulled"):
            engine.emit("The lever is already down. The bookshelf has moved.")
            return
        state.set_flag("library_lever_pulled", True)
        engine.emit(
            "You grip the lever and pull. Gears shriek somewhere behind the "
            "wall, and the great bookshelf grinds sideways across the floor.\n"
            "A narrow passage gapes to the WEST."
        )

    def _take_torch(self, engine: "GameEngine", state: "GameState") -> None:
        """Light the torch when it is picked up, brightening the armory."""
        state.set_flag("torch_lit", True)
        engine.emit("You strike the torch alight. Warm light spills into the dark.")

    def _use_golden_coin(self, engine: "GameEngine", state: "GameState") -> None:
        """Admire the coin. It does nothing, but says something funny."""
        engine.emit(
            "You flip the golden coin, catch it, and put it back in your pocket. "
            "It has no power here -- though it will certainly buy drinks elsewhere."
        )

    def _use_ancient_scroll(self, engine: "GameEngine", state: "GameState") -> None:
        """Read the scroll and trigger the secret ending."""
        state.set_flag("won", True)
        engine.emit(
            "You break the seal and unroll the scroll. The ink rearranges itself "
            "as you watch, spelling out a single sentence:\n\n"
            "    'THE DUNGEON WAS NEVER A PRISON. IT WAS A LIBRARY, AND YOU ARE "
            "THE AUTHOR NOW.'\n\n"
            "The torchlight folds inward. The stone walls become pages. Somewhere "
            "far above, a pen is lifted from the ink."
        )

    # -- rooms ------------------------------------------------------------- #

    def _build_rooms(self) -> None:
        """Create every room and wire the exits together."""
        self._add_room(
            Room(
                room_id="entrance",
                name="Entrance Hall",
                description=(
                    "A collapsed entry hall of cracked flagstones. Wind moans "
                    "through a broken portcullis to the north and the smell of "
                    "old paper drifts from the shelves beyond it."
                ),
                exits={
                    "north": Exit("north", "library"),
                    "east": Exit("east", "armory"),
                    "south": Exit("south", "garden"),
                },
                items=["rusted_key"],
            )
        )
        self._add_room(
            Room(
                room_id="library",
                name="Library",
                description=self._describe_library,
                exits={
                    "south": Exit("south", "entrance"),
                    "west": Exit(
                        "west",
                        "secret",
                        required_flag="library_lever_pulled",
                        locked_message=(
                            "The dusty bookshelf is wedged against the west wall. "
                            "It will not budge by hand -- perhaps there is some "
                            "mechanism in this room that could move it."
                        ),
                    ),
                },
                items=["lever"],
            )
        )
        self._add_room(
            Room(
                room_id="armory",
                name="Armory",
                description=self._describe_armory,
                exits={
                    "west": Exit("west", "entrance"),
                    "north": Exit(
                        "north",
                        "treasure",
                        required_item="rusted_key",
                        required_flag="armory_north_open",
                        locked_message=(
                            "A steel-bound door bars the way north. The lock is "
                            "old and stubborn: you would need a key -- something "
                            "rusted, perhaps."
                        ),
                        unlock_message=(
                            "You slide the rusted key into the lock. It grinds, "
                            "catches, and turns. The steel door swings open to "
                            "the NORTH."
                        ),
                    ),
                },
                items=["torch"],
            )
        )
        self._add_room(
            Room(
                room_id="treasure",
                name="Treasure Room",
                description=(
                    "A vaulted chamber of glinting dust. Scratched into the far "
                    "wall, above a dry fountain, someone has carved a riddle:\n\n"
                    "    'I have cities, but no houses. Mountains, but no trees. "
                    "Water, but no fish. What am I?'\n\n"
                    "Nobody has ever answered it. Nobody is left to try."
                ),
                exits={"south": Exit("south", "armory")},
                items=["golden_coin"],
            )
        )
        self._add_room(
            Room(
                room_id="secret",
                name="Secret Chamber",
                description=(
                    "A round room untouched by damp or time. Shelves curve around "
                    "the walls, and on a stone plinth rests a single scroll."
                ),
                exits={"east": Exit("east", "library")},
                items=["ancient_scroll"],
            )
        )
        self._add_room(
            Room(
                room_id="garden",
                name="Garden",
                description=(
                    "A walled garden open to a grey sky. Grass has cracked the "
                    "paving; a dry fountain still murmurs to itself.\n\n"
                    "You've found peace."
                ),
                exits={"north": Exit("north", "entrance")},
            )
        )

    def _add_room(self, room: Room) -> None:
        """Register a room by id."""
        self.rooms[room.room_id] = room

    @staticmethod
    def _describe_library(state: "GameState") -> str:
        """Describe the library, which changes once the lever is pulled."""
        base = (
            "Tall shelves lean under a ceiling of cobwebs. Most of the books have "
            "rotted into brown pulp, but the smell is almost respectable."
        )
        if state.get_flag("library_lever_pulled"):
            return (
                base
                + "\n\nThe great bookshelf has been dragged aside, baring a narrow "
                "passage to the WEST. The lever sits where you left it."
            )
        return (
            base
            + "\n\nA massive bookshelf dominates the west wall, wedged so firmly "
            "into the floor that not even a draftsman's ruler fits behind it."
        )

    @staticmethod
    def _describe_armory(state: "GameState") -> str:
        """Describe the armory, brighter once the torch is lit."""
        base = (
            "Racks of rotted spears line the walls. A steel-bound door stands "
            "closed to the north."
        )
        if state.get_flag("torch_lit"):
            return (
                base
                + "\n\nYour torch throws flickering light across the rusted racks, "
                "and long shadows dance along the ceiling."
            )
        return base + "\n\nThe dark here is thick enough to lean on."


# --------------------------------------------------------------------------- #
# Output helpers
# --------------------------------------------------------------------------- #


def banner() -> str:
    """Return the ASCII banner printed when the game starts.

    Returns:
        A multi-line banner string.
    """
    width = SEPARATOR_WIDTH
    title = "T H E   S M A L L   D U N G E O N"
    subtitle = "a text adventure in six rooms"
    lines: List[str] = [
        "+" + "-" * (width - 2) + "+",
        "|" + title.center(width - 2) + "|",
        "|" + subtitle.center(width - 2) + "|",
        "+" + "-" * (width - 2) + "+",
    ]
    return "\n".join(lines)


def victory_banner() -> str:
    """Return the ASCII banner printed when the secret ending is reached.

    Returns:
        A multi-line victory string.
    """
    width = SEPARATOR_WIDTH
    lines: List[str] = [
        "*" * width,
        "*" + "V I C T O R Y".center(width - 2) + "*",
        "*" + "You found the secret ending.".center(width - 2) + "*",
        "*" * width,
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #


class GameEngine:
    """Parses player input, mutates the :class:`GameState` and prints output.

    The engine owns the world tables (read-only after construction) and a
    single :class:`GameState` instance.  All output goes through :meth:`emit`,
    which both prints and records the message in the state's history.
    """

    def __init__(self, rooms: Dict[str, Room], items: Dict[str, Item], start_room: str) -> None:
        """Initialise the engine.

        Args:
            rooms: Mapping of room id -> :class:`Room`.
            items: Mapping of item id -> :class:`Item`.
            start_room: Id of the room the player begins in.
        """
        self._rooms: Dict[str, Room] = rooms
        self._items: Dict[str, Item] = items
        self.state: GameState = GameState(start_room)

    # -- world access ------------------------------------------------------ #

    def current_room(self) -> Room:
        """Return the room the player occupies."""
        return self._rooms[self.state.current_room]

    def get_item(self, item_id: str) -> Item:
        """Return an item by id.

        Args:
            item_id: The item identifier.

        Returns:
            The matching :class:`Item`.

        Raises:
            KeyError: If no such item exists.
        """
        return self._items[item_id]

    # -- output ------------------------------------------------------------ #

    def emit(self, message: str, record: bool = True) -> None:
        """Print a message and optionally record it in the history.

        Args:
            message: The text to print.
            record: Whether to append the message to the event log.
        """
        print(message)
        if record:
            self.state.record(message)

    def _result(self, message: str) -> None:
        """Print a rule followed by a command result."""
        print(SEPARATOR)
        self.emit(message)

    # -- parsing ----------------------------------------------------------- #

    @staticmethod
    def _normalise(raw: str) -> str:
        """Lower-case, strip punctuation and collapse whitespace.

        Args:
            raw: The raw line typed by the player.

        Returns:
            A normalised command string.
        """
        cleaned = raw.strip().lower()
        for ch in ".,!;:":
            cleaned = cleaned.replace(ch, " ")
        return " ".join(cleaned.split())

    def resolve_command(self, token: str) -> Optional[str]:
        """Map a typed word onto a canonical command.

        Resolution order: exact alias, unique prefix of an alias.

        Args:
            token: The first word of the player's input.

        Returns:
            A canonical command name, or ``None`` if unrecognised.
        """
        if token in COMMAND_ALIASES:
            return COMMAND_ALIASES[token]
        matches = {
            COMMAND_ALIASES[alias]
            for alias in COMMAND_ALIASES
            if alias.startswith(token) and len(alias) > len(token)
        }
        if len(matches) == 1:
            return matches.pop()
        return None

    @staticmethod
    def resolve_direction(token: str) -> Optional[str]:
        """Map a typed word onto a canonical direction.

        Args:
            token: A word such as ``"n"`` or ``"north"``.

        Returns:
            A canonical direction name, or ``None``.
        """
        return DIRECTION_ALIASES.get(token)

    def parse(self, raw: str) -> Tuple[Optional[str], str]:
        """Split a raw input line into a canonical verb and an argument.

        Handles bare directions (``"n"`` -> ``("go", "north")``), synonyms
        (``"grab key"`` -> ``("take", "key")``) and prefixes
        (``"inv"`` -> ``("inventory", "")``).

        Args:
            raw: The raw line typed by the player.

        Returns:
            A ``(verb, argument)`` tuple. ``verb`` is ``None`` for empty input
            or unrecognised commands.
        """
        text = self._normalise(raw)
        if not text:
            return None, ""

        verb_word, _, rest = text.partition(" ")
        rest = rest.strip()

        # A bare direction is a movement command.
        direction = self.resolve_direction(verb_word)
        if direction is not None:
            return "go", direction

        command = self.resolve_command(verb_word)
        if command is None:
            return None, text

        # "look at <item>" / "examine <item>": drop a leading preposition.
        if command == "look_at":
            for prefix in ("at ", "upon "):
                if rest.startswith(prefix):
                    rest = rest[len(prefix) :].strip()
                    break
        if command == "go" and not rest:
            return "go", ""
        return command, rest

    # -- item matching ----------------------------------------------------- #

    @staticmethod
    def _clean_term(term: str) -> str:
        """Strip stop words from an item phrase.

        Args:
            term: A phrase typed by the player.

        Returns:
            The phrase with leading articles removed.
        """
        words = term.split()
        while words and words[0] in STOP_WORDS:
            words.pop(0)
        return " ".join(words)

    def _score_item(self, item_id: str, term: str) -> int:
        """Score how well an item matches a search term.

        Args:
            item_id: Id of the candidate item.
            term: The cleaned search phrase.

        Returns:
            0 for no match, 1 for a weak match, 2 for a prefix match and
            3 for an exact id/name match.
        """
        item = self._items[item_id]
        name = item.name.lower()
        words = term.split()
        if item_id == term or name == term:
            return 3
        if name.startswith(term):
            return 2
        if term in name:
            return 1
        if words and all(word in name for word in words):
            return 1
        return 0

    def resolve_item(self, term: str, pool: Sequence[str]) -> Optional[str]:
        """Find the item in ``pool`` that best matches ``term``.

        Args:
            term: The phrase typed by the player.
            pool: Candidate item ids.

        Returns:
            The matching item id, or ``None`` if nothing matched unambiguously.
        """
        cleaned = self._clean_term(term)
        if not cleaned or not pool:
            return None
        scored: List[Tuple[int, str]] = [
            (self._score_item(item_id, cleaned), item_id) for item_id in pool
        ]
        best = max(score for score, _ in scored)
        if best == 0:
            return None
        winners = [item_id for score, item_id in scored if score == best]
        if len(winners) > 1:
            names = ", ".join(sorted(self._items[i].name for i in winners))
            self.emit(f"Which one did you mean? ({names})")
            return None
        return winners[0]

    # -- rendering --------------------------------------------------------- #

    def _item_line(self, item_ids: Sequence[str]) -> str:
        """Return a rendered list of item names.

        Args:
            item_ids: Item ids to render.

        Returns:
            A phrase such as ``"a rusted key, a torch"``.
        """
        names = [self._items[item_id].name for item_id in item_ids]
        if not names:
            return ""
        if len(names) == 1:
            return f"a {names[0]}"
        return ", ".join(names[:-1]) + f" and a {names[-1]}"

    def render_room(self) -> str:
        """Render the current room: title, description, items and exits.

        Returns:
            A multi-line description of the current room.
        """
        room = self.current_room()
        parts: List[str] = [room.name.upper(), "", room.render_description(self.state)]
        if room.items:
            parts.append("")
            parts.append(f"You can see {self._item_line(room.items)} here.")
        parts.append("")
        parts.append(f"Exits: {room.exit_labels(self.state)}.")
        return "\n".join(parts)

    # -- commands ---------------------------------------------------------- #

    def cmd_look(self, _argument: str) -> None:
        """Describe the current room and everything visible in it."""
        self._result(self.render_room())

    def cmd_look_at(self, argument: str) -> None:
        """Examine an item in the room or in the inventory.

        Args:
            argument: The item phrase typed by the player.
        """
        if not argument:
            self.cmd_look("")
            return
        pool = list(self.current_room().items) + list(self.state.inventory)
        item_id = self.resolve_item(argument, pool)
        if item_id is None:
            self._result(f"You see no '{self._clean_term(argument)}' here.")
            return
        self._result(self._items[item_id].render_description(self.state))

    def cmd_go(self, argument: str) -> None:
        """Move the player in a direction, handling locked doors.

        Args:
            argument: A canonical direction name.
        """
        if not argument:
            self._result("Go where? Try 'north', 'south', 'east' or 'west'.")
            return
        direction = self.resolve_direction(argument)
        if direction is None:
            self._result(f"'{argument}' is not a direction you can travel.")
            return

        room = self.current_room()
        exit_ = room.exits.get(direction)
        if exit_ is None:
            self._result(f"You cannot go {direction} from here.")
            return

        if exit_.is_locked(self.state):
            key_id = exit_.required_item
            if key_id is not None and self.state.has_item(key_id):
                self.state.set_flag(exit_.required_flag or f"{room.room_id}_{direction}_open", True)
                self._result(exit_.unlock_message or "The lock yields.")
            else:
                self._result(exit_.locked_message)
                return

        self.state.current_room = exit_.target
        first_visit = exit_.target not in self.state.visited
        self.state.visited.add(exit_.target)
        message = f"You travel {direction}.\n\n" + self.render_room()
        if first_visit:
            message += "\n\n(New place discovered.)"
        self._result(message)

    def cmd_take(self, argument: str) -> None:
        """Pick up an item lying in the current room.

        Args:
            argument: The item phrase typed by the player.
        """
        if not argument:
            self._result("Take what?")
            return
        room = self.current_room()
        item_id = self.resolve_item(argument, room.items)
        if item_id is None:
            self._result(f"There is no '{self._clean_term(argument)}' here to take.")
            return
        item = self._items[item_id]
        if not item.portable:
            self._result(f"The {item.name} is far too heavy to carry.")
            return
        room.items.remove(item_id)
        self.state.add_item(item_id)
        self._result(f"You take the {item.name}.")
        if item.on_take is not None:
            item.on_take(self, self.state)

    def cmd_drop(self, argument: str) -> None:
        """Drop an item from the inventory into the current room.

        Args:
            argument: The item phrase typed by the player.
        """
        if not argument:
            self._result("Drop what?")
            return
        item_id = self.resolve_item(argument, list(self.state.inventory))
        if item_id is None:
            self._result(f"You are not carrying '{self._clean_term(argument)}'.")
            return
        item = self._items[item_id]
        self.state.remove_item(item_id)
        self.current_room().items.append(item_id)
        self._result(f"You drop the {item.name}.")

    def cmd_inventory(self, _argument: str) -> None:
        """List the contents of the player's inventory."""
        if not self.state.inventory:
            self._result("You are carrying nothing but your wits.")
            return
        lines = ["You are carrying:"]
        for item_id in self.state.inventory:
            lines.append(f"  - {self._items[item_id].name}")
        self._result("\n".join(lines))

    def cmd_use(self, argument: str) -> None:
        """Activate an item's ``on_use`` behaviour.

        Args:
            argument: The item phrase typed by the player.
        """
        if not argument:
            self._result("Use what?")
            return
        pool = list(self.state.inventory) + list(self.current_room().items)
        item_id = self.resolve_item(argument, pool)
        if item_id is None:
            self._result(f"You see no '{self._clean_term(argument)}' here.")
            return
        item = self._items[item_id]
        if item.on_use is None:
            self._result(f"The {item.name} does nothing useful on its own.")
            return
        item.on_use(self, self.state)
        if self.state.get_flag("won"):
            print(SEPARATOR)
            self.emit(victory_banner())
            self.emit("Type 'quit' to leave the dungeon, or keep exploring.")

    def cmd_help(self, _argument: str) -> None:
        """Print the list of available commands."""
        lines = [
            "Available commands:",
            "  look / l ................. describe the current room",
            "  look at <item> / x <item>  examine something",
            "  go <dir> / n / s / e / w ... travel (also: move, walk)",
            "  take <item> .............. pick something up (also: grab, get)",
            "  drop <item> .............. put something down",
            "  inventory / i ............ list what you carry",
            "  use <item> ............... activate an item (also: read, pull)",
            "  history .................. show the last events",
            "  help ..................... show this list",
            "  quit ..................... leave the dungeon",
            "",
            "Tip: abbreviations work -- 'inv', 'ex key' and 'n' are all fine.",
        ]
        self._result("\n".join(lines))

    def cmd_history(self, _argument: str) -> None:
        """Print the last few recorded events."""
        entries = self.state.recent_history()
        if not entries:
            self._result("Nothing has happened yet.")
            return
        lines = [f"Last {len(entries)} event(s):"]
        for index, entry in enumerate(entries, start=1):
            first_line = entry.splitlines()[0] if entry.splitlines() else entry
            lines.append(f"  {index:>2}. {first_line}")
        self._result("\n".join(lines))

    def cmd_quit(self, _argument: str) -> bool:
        """End the game.

        Returns:
            ``False`` always; present for uniform dispatch signatures.
        """
        self._result("Leaving the dungeon. Farewell, adventurer.")
        return False

    # -- dispatch ---------------------------------------------------------- #

    def _dispatch(self, command: Optional[str], argument: str) -> bool:
        """Route a parsed command to its handler.

        Args:
            command: A canonical command name, or ``None``.
            argument: The remainder of the input line.

        Returns:
            ``False`` if the game should stop, ``True`` otherwise.
        """
        handlers: Dict[str, Callable[[str], bool]] = {
            "look": lambda arg: (self.cmd_look(arg), True)[1],
            "look_at": lambda arg: (self.cmd_look_at(arg), True)[1],
            "go": lambda arg: (self.cmd_go(arg), True)[1],
            "take": lambda arg: (self.cmd_take(arg), True)[1],
            "drop": lambda arg: (self.cmd_drop(arg), True)[1],
            "inventory": lambda arg: (self.cmd_inventory(arg), True)[1],
            "use": lambda arg: (self.cmd_use(arg), True)[1],
            "help": lambda arg: (self.cmd_help(arg), True)[1],
            "history": lambda arg: (self.cmd_history(arg), True)[1],
            "quit": self.cmd_quit,
        }
        if command is None:
            self._result(
                "I don't understand that. Type 'help' for a list of commands."
            )
            return True
        handler = handlers.get(command)
        if handler is None:  # pragma: no cover - defensive
            self._result("That command is not implemented.")
            return True
        return handler(argument)

    def handle_line(self, raw: str) -> bool:
        """Parse and execute one line of input.

        Args:
            raw: The raw line typed by the player.

        Returns:
            ``False`` if the game should stop, ``True`` otherwise.
        """
        command, argument = self.parse(raw)
        return self._dispatch(command, argument)

    # -- main loop --------------------------------------------------------- #

    def run(self) -> None:
        """Run the read-eval-print loop until the player quits."""
        print(banner())
        print(SEPARATOR)
        self.emit(self.render_room())
        self.emit("Type 'help' if you get stuck.")
        while True:
            try:
                raw = input("\n> ")
            except (EOFError, KeyboardInterrupt):
                print()
                self.emit("The dungeon releases you. Goodbye!")
                return
            if not self.handle_line(raw):
                return


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main() -> None:
    """Build the dungeon, print the banner and run the game loop."""
    dungeon = Dungeon()
    dungeon.build()
    engine = GameEngine(dungeon.rooms, dungeon.items, dungeon.start_room)
    try:
        engine.run()
    except Exception as exc:  # pragma: no cover - last-resort safety net
        print(f"\nAn unexpected error occurred: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
