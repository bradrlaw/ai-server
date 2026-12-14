```python
#!/usr/bin/env python3
"""The Lost Dungeon -- a tiny, dependency-free text adventure engine.

The module is organised in four layers, from the concrete to the abstract:

* **World model** -- :class:`Item`, :class:`Door` and :class:`Room` describe
  the dungeon.  They are plain data plus a couple of tiny behaviours.
* **State** -- :class:`GameState` owns *all* mutable player progress: current
  room, inventory, visited rooms, boolean flags and the event log.
* **Engine** -- :class:`GameEngine` parses player input, dispatches commands,
  mutates the state and renders output.  It never touches module-level state.
* **Authoring / CLI** -- :func:`build_dungeon` creates the sample world and
  :func:`main` runs the read-eval-print loop.

Only the Python standard library is used.  Run it with::

    python the_lost_dungeon.py
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import (
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

# =========================================================================== #
#  Constants and presentation helpers                                        #
# =========================================================================== #

RULE_WIDTH: int = 66
RULE: str = "=" * RULE_WIDTH
THIN_RULE: str = "-" * RULE_WIDTH
PROMPT: str = "> "

#: How many entries the ``history`` command shows.
HISTORY_LENGTH: int = 10

#: Identifier of the room the player starts in.
START_ROOM: str = "entrance_hall"

# -- Story flags (kept as constants so typos become NameErrors, not bugs) ---
FLAG_SECRET_PASSAGE: str = "secret_passage_open"
FLAG_ARMORY_LIT: str = "armory_lit"
FLAG_WON: str = "won"

BANNER: str = """
==================================================================
   ####.   #...#   #...#    .####   #####    .###.   #...#
   #...#   #...#   ##..#   #....   #....   #...#   ##..#
   #...#   #...#   #.#.#  #..##   ####.   #...#   #.#.#
   #...#   #...#   #..##  #...#   #....   #...#   #..##
   ####.   .###.   #...#  .###.   #####   .###.   #...#

           T H E   L O S T   D U N G E O N
      ~ a tiny dungeon adventure in one plain Python file ~
==================================================================
"""

_VICTORY_TEXT: str = """
*** SECRET ENDING UNLOCKED ***

You read the words, and the words read you back.
The dungeon was never a prison -- it was a library
that forgot how to be read.

Thank you for playing!
Type "quit" whenever you are ready for the daylight.
"""

FAREWELL: str = """
The dungeon closes quietly behind you.
Farewell, and mind the step on your way out.
"""


def _boxed(text: str, width: int = 62) -> str:
    """Render *text* inside a simple ASCII box.

    Args:
        text: The message to box.  Surrounding blank lines are trimmed.
        width: Total width of the box, borders included.

    Returns:
        A multi-line string containing the boxed message.
    """
    border = "*" * width
    lines: List[str] = [border]
    for line in text.strip("\n").splitlines():
        lines.append("*" + line.center(width - 2) + "*")
    lines.append(border)
    return "\n".join(lines)


VICTORY_BANNER: str = _boxed(_VICTORY_TEXT)


# =========================================================================== #
#  Errors and small text helpers                                             #
# =========================================================================== #


class GameError(Exception):
    """Raised when the player does something the game can politely refuse.

    The message of a :class:`GameError` is written *for the player*, so the
    engine can surface it verbatim instead of crashing or printing a traceback.
    """


def _strip_article(text: str) -> str:
    """Remove leading articles/determiners from *text*.

    >>> _strip_article("the rusted key")
    'rusted key'
    """
    words = text.lower().split()
    while words and words[0] in {"the", "a", "an", "some", "my", "that", "this"}:
        words = words[1:]
    return " ".join(words).strip()


def _summarise(text: str, limit: int = 72) -> str:
    """Return the first meaningful line of *text*, truncated to *limit* chars."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            if len(stripped) > limit:
                return stripped[: limit - 3] + "..."
            return stripped
    return "(nothing)"


def _match_score(needle: str, name: str) -> int:
    """Score how well the query *needle* matches an item *name* (higher = better).

    The scoring is deliberately simple and deterministic:

    ======  =====================================================
    Score   Meaning
    ======  =====================================================
    4       Exact match (ignoring case and articles)
    3       Same number of words, each word a prefix of the other
    2       Every query word appears inside some word of the name
    1       Any query word appears somewhere in the name
    0       No match at all
    ======  =====================================================
    """
    name_lower = name.lower()
    if needle == name_lower:
        return 4
    name_tokens = name_lower.split()
    query_tokens = needle.split()
    if query_tokens == name_tokens:
        return 4
    if len(query_tokens) == len(name_tokens) and all(
        q.startswith(n) or n.startswith(q) for q, n in zip(query_tokens, name_tokens)
    ):
        return 3
    if all(
        any(q == n or q in n or n in q for n in name_tokens) for q in query_tokens
    ):
        return 2
    if any(q in name_lower for q in query_tokens if len(q) > 2):
        return 1
    return 0


def _match_item(query: str, candidates: Sequence["Item"], context: str) -> "Item":
    """Return the single candidate that best matches *query*.

    Args:
        query: The raw phrase the player typed (articles are stripped).
        candidates: Items the query could possibly refer to.
        context: Noun used in error messages, e.g. ``"item"``.

    Returns:
        The best matching :class:`Item`.

    Raises:
        GameError: If nothing matches, or if several candidates tie for best.
    """
    if not candidates:
        raise GameError("You see nothing like that here.")
    needle = _strip_article(query)
    if not needle:
        raise GameError(f"Which {context} did you mean?")

    scored = [(_match_score(needle, item.name), item) for item in candidates]
    best = max(score for score, _ in scored)
    if best == 0:
        raise GameError(f"You don't see any {context} called '{query}' here.")
    winners = [item for score, item in scored if score == best]
    if len(winners) > 1:
        names = " or ".join(sorted(item.name for item in winners))
        raise GameError(f"'{query}' could mean the {names}. Be a little more specific.")
    return winners[0]


# =========================================================================== #
#  World model                                                               #
# =========================================================================== #


@dataclass
class Item:
    """A thing the player can see, carry, drop and (optionally) use.

    Attributes:
        item_id: Unique key used by :class:`Room` and :class:`GameState`.
        name: Display name, e.g. ``"rusted key"``.
        description: Text shown by ``look at <item>``.
        on_use: Optional callback invoked by ``use <item>``.  It receives the
            owning :class:`GameEngine`, may mutate the game state, and may
            return a string that is shown to the player afterwards.
        on_take: Optional callback invoked when the item is picked up; behaves
            exactly like :attr:`on_use`.
        takeable: ``False`` marks the item as scenery that cannot be carried.
        untakeable_message: Message used when ``take`` is attempted on
            scenery.  Falls back to a generic refusal.
    """

    item_id: str
    name: str
    description: str
    on_use: Optional[Callable[["GameEngine"], Optional[str]]] = None
    on_take: Optional[Callable[["GameEngine"], Optional[str]]] = None
    takeable: bool = True
    untakeable_message: Optional[str] = None


@dataclass
class Door:
    """An optional constraint attached to one of a room's exits.

    A door is either :attr:`locked` outright (and then usually needs
    :attr:`requires_item`), or it is gated behind a story *flag* such as
    ``FLAG_SECRET_PASSAGE``.  Either way, once :meth:`unlock` has been called
    the door stays open for the rest of the game.

    Attributes:
        target: Id of the room the door leads to.
        locked: Whether the door currently blocks passage.
        requires_item: Item id that opens the door automatically when the
            player tries to walk through while carrying it.
        unlock_flag: If set, the door counts as open while this flag is true.
        locked_message: Explanation shown when the player is turned away.
        unlock_message: Flavour text shown when the door is forced open.
    """

    target: str
    locked: bool = True
    requires_item: Optional[str] = None
    unlock_flag: Optional[str] = None
    locked_message: str = "The way is barred."
    unlock_message: Optional[str] = None

    def is_locked(self, state: "GameState") -> bool:
        """Return ``True`` if the player may not pass right now."""
        if not self.locked:
            return False
        if self.unlock_flag is not None and state.has_flag(self.unlock_flag):
            return False
        return True

    def unlock(self, state: "GameState") -> None:
        """Permanently open the door and record any associated flag."""
        self.locked = False
        if self.unlock_flag is not None:
            state.set_flag(self.unlock_flag, True)


@dataclass
class Room:
    """A single location in the dungeon.

    Attributes:
        room_id: Unique key for the room.
        name: Display name, e.g. ``"Entrance Hall"``.
        description: Either a static string or a callable taking the current
            :class:`GameState` and returning the description.  Callables let a
            room's prose change as story flags are set.
        exits: Mapping of direction -> target room id.  This lists *every*
            way out, including ways that are currently locked.
        doors: Optional per-direction :class:`Door` constraints.
        items: Ids of the items currently lying in the room.
    """

    room_id: str
    name: str
    description: Union[str, Callable[["GameState"], str]]
    exits: Dict[str, str] = field(default_factory=dict)
    doors: Dict[str, Door] = field(default_factory=dict)
    items: List[str] = field(default_factory=list)

    def get_description(self, state: "GameState") -> str:
        """Return this room's description, resolving callables against *state*."""
        if callable(self.description):
            return str(self.description(state))
        return self.description

    def add_exit(
        self, direction: str, target: str, door: Optional[Door] = None
    ) -> "Room":
        """Add an exit and optionally its door; returns ``self`` for chaining.

        Args:
            direction: Canonical direction, e.g. ``"north"``.
            target: Id of the room the exit leads to.
            door: Optional :class:`Door` constraint for that direction.

        Returns:
            This room, so calls can be chained while building the world.
        """
        self.exits[direction] = target
        if door is not None:
            self.doors[direction] = door
        return self


# =========================================================================== #
#  Game state                                                                #
# =========================================================================== #


@dataclass
class GameState:
    """Every piece of mutable progress in one place.

    Attributes:
        current_room: Id of the room the player occupies.
        inventory: Ids of the items the player is carrying.
        visited: Ids of rooms the player has entered at least once.
        flags: Boolean story switches (``"lever_pulled"``, ``"won"``, ...).
        history: Log of every message the engine has produced.
        turn: Number of commands processed so far.
    """

    current_room: str
    inventory: List[str] = field(default_factory=list)
    visited: Set[str] = field(default_factory=set)
    flags: Dict[str, bool] = field(default_factory=dict)
    history: List[str] = field(default_factory=list)
    turn: int = 0

    def __post_init__(self) -> None:
        """Mark the starting room as already visited."""
        self.visited.add(self.current_room)

    # -- flags -------------------------------------------------------------

    def has_flag(self, name: str) -> bool:
        """Return ``True`` if the story flag *name* has been set."""
        return bool(self.flags.get(name, False))

    def set_flag(self, name: str, value: bool = True) -> None:
        """Set (or clear) the story flag *name*."""
        self.flags[name] = bool(value)

    # -- inventory ---------------------------------------------------------

    def has_item(self, item_id: str) -> bool:
        """Return ``True`` if the player is carrying *item_id*."""
        return item_id in self.inventory

    def add_item(self, item_id: str) -> None:
        """Put *item_id* into the inventory (idempotent)."""
        if item_id not in self.inventory:
            self.inventory.append(item_id)

    def remove_item(self, item_id: str) -> bool:
        """Remove *item_id* from the inventory; return whether it was there."""
        if item_id in self.inventory:
            self.inventory.remove(item_id)
            return True
        return False

    # -- history -----------------------------------------------------------

    def record(self, message: str) -> None:
        """Append *message* to the event log (empty messages are ignored)."""
        text = message.strip()
        if text:
            self.history.append(text)

    def recent_history(self, count: int = HISTORY_LENGTH) -> List[Tuple[int, str]]:
        """Return the last *count* events as ``(event_number, text)`` pairs."""
        start = max(0, len(self.history) - count)
        return [
            (index + 1, text)
            for index, text in enumerate(self.history[start:], start=start)
        ]


@dataclass
class CommandResult:
    """The outcome of a single command.

    Attributes:
        text: Message to display (may be empty, meaning "print nothing").
        quit: ``True`` when the player asked to leave the game.
        victory: ``True`` when the secret ending has just been reached.
    """

    text: str = ""
    quit: bool = False
    victory: bool = False


# =========================================================================== #
#  Command vocabulary                                                        #
# =========================================================================== #

#: Canonical command names, in the order they are shown by ``help``.
COMMANDS: Tuple[str, ...] = (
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

#: Every accepted spelling, abbreviation and synonym -> canonical command.
COMMAND_ALIASES: Dict[str, str] = {
    "look": "look",
    "l": "look",
    "examine": "look",
    "x": "look",
    "inspect": "look",
    "read": "look",
    "go": "go",
    "move": "go",
    "walk": "go",
    "travel": "go",
    "head": "go",
    "take": "take",
    "get": "take",
    "grab": "take",
    "pick": "take",
    "carry": "take",
    "drop": "drop",
    "leave": "drop",
    "put": "drop",
    "inventory": "inventory",
    "inv": "inventory",
    "i": "inventory",
    "bag": "inventory",
    "use": "use",
    "pull": "use",
    "push": "use",
    "activate": "use",
    "light": "use",
    "help": "help",
    "?": "help",
    "commands": "help",
    "history": "history",
    "log": "history",
    "events": "history",
    "quit": "quit",
    "exit": "quit",
    "q": "quit",
    "bye": "quit",
}

#: Multi-word verb phrases rewritten before parsing.
MULTIWORD_PHRASES: Tuple[Tuple[str, str], ...] = (
    ("pick up ", "take "),
    ("pick ", "take "),
    ("put down ", "drop "),
    ("put ", "drop "),
    ("go to ", "go "),
    ("walk to ", "go "),
    ("move to ", "go "),
    ("head to ", "go "),
    ("look at ", "look at "),
    ("examine ", "look at "),
)

#: Directions the player may type, including single-letter shortcuts.
DIRECTION_ALIASES: Dict[str, str] = {
    "n": "north",
    "north": "north",
    "s": "south",
    "south": "south",
    "e": "east",
    "east": "east",
    "w": "west",
    "west": "west",
    "u": "up",
    "up": "up",
    "d": "down",
    "down": "down",
}

#: Preferred order for listing exits.
DIRECTION_ORDER: Tuple[str, ...] = ("north", "east", "south", "west", "up", "down")

#: One-line description of each command, used by ``help``.
COMMAND_HELP: Dict[str, str] = {
    "look": "describe the room -- or 'look at <item>'",
    "go": "move in a direction (north/south/east/west)",
    "take": "pick an item up",
    "drop": "leave an item behind",
    "inventory": "list what you are carrying",
    "use": "activate an item (pull, read, light...)",
    "help": "show this list of commands",
    "history": "print the last 10 events",
    "quit": "leave the dungeon",
}


# =========================================================================== #
#  The engine                                                                #
# =========================================================================== #


class GameEngine:
    """Parses player input, routes commands and renders the world.

    The engine owns the world (rooms and items) and the :class:`GameState`.
    It keeps no module-level mutable state, so several independent games can
    run side by side in the same process.
    """

    def __init__(
        self,
        rooms: Mapping[str, Room],
        items: Mapping[str, Item],
        state: GameState,
    ) -> None:
        """Initialise the engine.

        Args:
            rooms: All rooms, keyed by room id.
            items: All items, keyed by item id.
            state: The mutable game state to drive.

        Raises:
            ValueError: If the world graph is inconsistent (unknown exits or
                dangling item ids).  This is an authoring bug, not a player
                error, so it raises loudly.
        """
        self.rooms: Dict[str, Room] = dict(rooms)
        self.items: Dict[str, Item] = dict(items)
        self.state: GameState = state
        self._handlers: Dict[str, Callable[[str], CommandResult]] = {
            "look": self.cmd_look,
            "go": self.cmd_go,
            "take": self.cmd_take,
            "drop": self.cmd_drop,
            "inventory": self.cmd_inventory,
            "use": self.cmd_use,
            "help": self.cmd_help,
            "history": self.cmd_history,
            "quit": self.cmd_quit,
        }
        self._validate()

    # -- public API --------------------------------------------------------

    def execute(self, raw_input: str) -> CommandResult:
        """Parse *raw_input*, run the matching command and return its output.

        Player-facing errors (unknown items, locked doors, ...) are caught and
        converted into friendly messages; anything else propagates.

        Args:
            raw_input: The line the player typed.

        Returns:
            A :class:`CommandResult` describing what to print.
        """
        text = " ".join((raw_input or "").strip().split())
        if not text:
            return CommandResult()

        name, argument = self._parse(text)
        handler = self._handlers.get(name)
        if handler is None:
            result = CommandResult(
                text=(
                    f"I don't recognise '{name}'. "
                    "Type 'help' to see what you can do."
                )
            )
        else:
            try:
                result = handler(argument)
            except GameError as exc:
                result = CommandResult(text=str(exc))

        self.state.record(result.text)
        self.state.turn += 1
        return result

    def render_room(self) -> str:
        """Return the full description of the room the player is standing in."""
        room = self.current_room
        heading = room.name.upper()
        lines: List[str] = [heading, "-" * len(heading), room.get_description(self.state)]

        exits = self._describe_exits(room)
        lines.append("")
        lines.append("Exits: " + exits)

        visible = [self.items[item_id] for item_id in room.items]
        if visible:
            lines.append(
                "You can see: " + ", ".join(sorted(item.name for item in visible))
            )
        return "\n".join(lines)

    def describe_item(self, query: str) -> str:
        """Return a formatted description of the item matching *query*.

        Raises:
            GameError: If no carried or visible item matches.
        """
        item = _match_item(query, self._visible_items(), "item")
        return f"{item.name}\n{'-' * len(item.name)}\n{item.description}"

    def epilogue(self) -> str:
        """Return a short summary of the run, printed when the player quits."""
        state = self.state
        return (
            f"You leave after {state.turn} command(s), having visited "
            f"{len(state.visited)} of {len(self.rooms)} rooms and carrying "
            f"{len(state.inventory)} item(s)."
        )

    @property
    def current_room(self) -> Room:
        """The :class:`Room` the player currently occupies."""
        return self.rooms[self.state.current_room]

    # -- internal helpers --------------------------------------------------

    def _validate(self) -> None:
        """Sanity-check the world graph; raise ``ValueError`` if it is broken."""
        if self.state.current_room not in self.rooms:
            raise ValueError(
                f"GameState starts in unknown room {self.state.current_room!r}."
            )
        for room_id, room in self.rooms.items():
            for direction, target in room.exits.items():
                if target not in self.rooms:
                    raise ValueError(
                        f"Room {room_id!r}: exit {direction!r} leads to unknown "
                        f"room {target!r}."
                    )
            for direction, door in room.doors.items():
                if direction not in room.exits:
                    raise ValueError(f"Room {room_id!r}: door without exit {direction!r}.")
                if door.target != room.exits[direction]:
                    raise ValueError(
                        f"Room {room_id!r}: door {direction!r} points somewhere else."
                    )
                if door.requires_item is not None and door.requires_item not in self.items:
                    raise ValueError(
                        f"Room {room_id!r}: door {direction!r} needs unknown item "
                        f"{door.requires_item!r}."
                    )
            for item_id in room.items:
                if item_id not in self.items:
                    raise ValueError(f"Room {room_id!r} holds unknown item {item_id!r}.")
        for item_id in self.state.inventory:
            if item_id not in self.items:
                raise ValueError(f"Inventory holds unknown item {item_id!r}.")

    def _visible_items(self) -> List[Item]:
        """Return the items in the current room plus everything carried."""
        return [self.items[item_id] for item_id in self.state.inventory] + [
            self.items[item_id] for item_id in self.current_room.items
        ]

    def _describe_exits(self, room: Room) -> str:
        """Render the room's exits, marking locked ones."""
        listed = [
            direction
            for direction in DIRECTION_ORDER
            if direction in room.exits
        ]
        listed.extend(sorted(d for d in room.exits if d not in DIRECTION_ORDER))

        parts: List[str] = []
        for direction in listed:
            door = room.doors.get(direction)
            if door is not None and door.is_locked(self.state):
                parts.append(f"{direction} (locked)")
            else:
                parts.append(direction)
        return ", ".join(parts) if parts else "none"

    # -- parsing -----------------------------------------------------------

    def _parse(self, text: str) -> Tuple[str, str]:
        """Split a raw line into ``(canonical_command, argument)``.

        Handles case folding, multi-word verb phrases ("pick up the key"),
        bare directions ("n"), synonyms ("grab") and unique prefixes ("inv").

        Args:
            text: An already whitespace-normalised, non-empty command line.

        Returns:
            A tuple of the canonical command name and its argument.  If the
            command is unknown the raw verb is returned unchanged so the
            caller can produce a helpful error.
        """
        cleaned = text.strip().lower().strip(" .!?")
        if cleaned.startswith("please "):
            cleaned = cleaned[len("please ") :]

        for phrase, replacement in MULTIWORD_PHRASES:
            if cleaned.startswith(phrase):
                cleaned = replacement + cleaned[len(phrase) :]
                break

        verb, _, rest = cleaned.partition(" ")
        rest = rest.strip()

        # A bare direction ("north", "n") is shorthand for "go <direction>".
        if verb in DIRECTION_ALIASES and not rest:
            return "go", DIRECTION_ALIASES[verb]

        return self._resolve_command(verb), rest

    def _resolve_command(self, verb: str) -> str:
        """Map a typed verb onto a canonical command name.

        Exact aliases and synonyms win; otherwise a unique prefix is accepted
        ("inv" -> "inventory", "mov" -> "go").  Unknown verbs are returned
        unchanged.
        """
        if verb in COMMAND_ALIASES:
            return COMMAND_ALIASES[verb]

        matches = {
            canonical
            for alias, canonical in COMMAND_ALIASES.items()
            if alias.startswith(verb) or canonical.startswith(verb)
        }
        if len(matches) == 1:
            return matches.pop()
        return verb

    def _normalise_direction(self, argument: str) -> str:
        """Return the canonical direction for *argument*.

        Raises:
            GameError: If the argument is not a recognisable direction.
        """
        key = _strip_article(argument)
        if not key:
            raise GameError("Go where? Try 'go north', 'go east', ...")
        if key in DIRECTION_ALIASES:
            return DIRECTION_ALIASES[key]

        matches = {
            canonical
            for alias, canonical in DIRECTION_ALIASES.items()
            if alias.startswith(key)
        }
        if len(matches) == 1:
            return matches.pop()
        raise GameError(
            f"I don't understand the direction '{argument}'. "
            "Try north, south, east or west."
        )

    # -- commands ----------------------------------------------------------

    def cmd_look(self, argument: str) -> CommandResult:
        """Handle ``look``, ``look at <item>`` and ``examine <item>``."""
        target = _strip_article(argument)
        if target.startswith("at "):
            target = _strip_article(target[3:])
        if target in {"", "room", "around", "about", "here", "everything"}:
            return CommandResult(text=self.render_room())
        return CommandResult(text=self.describe_item(target))

    def cmd_go(self, argument: str) -> CommandResult:
        """Handle movement, including locked doors and auto-used keys.

        Raises:
            GameError: If the direction does not exist or the way is barred.
        """
        direction = self._normalise_direction(argument)
        room = self.current_room
        target = room.exits.get(direction)
        if target is None:
            raise GameError(
                f"You can't go {direction} from the {room.name}. "
                f"Exits: {self._describe_exits(room)}."
            )

        preamble = ""
        door = room.doors.get(direction)
        if door is not None and door.is_locked(self.state):
            if door.requires_item is not None and self.state.has_item(
                door.requires_item
            ):
                door.unlock(self.state)
                preamble = door.unlock_message or "The way creaks open."
            else:
                raise GameError(door.locked_message)

        self.state.current_room = target
        self.state.visited.add(target)

        body = self.render_room()
        return CommandResult(text=f"{preamble}\n\n{body}" if preamble else body)

    def cmd_take(self, argument: str) -> CommandResult:
        """Handle ``take <item>`` / ``grab <item>`` / ``pick up <item>``.

        Raises:
            GameError: If the item is not in the room or cannot be carried.
        """
        room = self.current_room
        item = _match_item(argument, [self.items[i] for i in room.items], "item")

        if not item.takeable:
            raise GameError(
                item.untakeable_message
                or f"The {item.name} is far too heavy to carry."
            )

        room.items.remove(item.item_id)
        self.state.add_item(item.item_id)

        text = f"You pick up the {item.name}."
        extra = item.on_take(self) if item.on_take is not None else None
        if extra:
            text = f"{text}\n{extra}"
        return CommandResult(text=text)

    def cmd_drop(self, argument: str) -> CommandResult:
        """Handle ``drop <item>``: move an item from the inventory to the room.

        Raises:
            GameError: If the player is not carrying the item.
        """
        candidates = [self.items[item_id] for item_id in self.state.inventory]
        item = _match_item(argument, candidates, "item")

        self.state.remove_item(item.item_id)
        self.current_room.items.append(item.item_id)
        return CommandResult(text=f"You set the {item.name} down.")

    def cmd_inventory(self, argument: str) -> CommandResult:
        """Handle ``inventory`` / ``i``: list everything the player carries."""
        if not self.state.inventory:
            return CommandResult(
                text="You are carrying nothing but lint and good intentions."
            )
        lines = ["You are carrying:"]
        lines.extend(
            f"  * {self.items[item_id].name}" for item_id in self.state.inventory
        )
        return CommandResult(text="\n".join(lines))

    def cmd_use(self, argument: str) -> CommandResult:
        """Handle ``use <item>`` for items in hand *or* in the room.

        Items that sit in the room (a lever, an inscription) may be used too,
        which is what makes wall-mounted mechanisms work naturally.
        """
        candidates = [self.items[i] for i in self.state.inventory]
        candidates += [self.items[i] for i in self.current_room.items]
        item = _match_item(argument, candidates, "item")

        if item.on_use is None:
            return CommandResult(
                text=f"Nothing happens when you use the {item.name}."
            )

        effect = item.on_use(self)
        return CommandResult(
            text=effect or "Nothing seems to happen.",
            victory=self.state.has_flag(FLAG_WON),
        )

    def cmd_help(self, argument: str) -> CommandResult:
        """Handle ``help``: print every available command."""
        width = max(len(name) for name in COMMANDS)
        lines = ["Available commands:", ""]
        for name in COMMANDS:
            lines.append(f"  {name.ljust(width)}  {COMMAND_HELP[name]}")
        lines.append("")
        lines.append(
            "Shortcuts: 'n'/'s'/'e'/'w' for directions, 'i' for inventory,"
        )
        lines.append(
            "and most words may be abbreviated ('inv', 'ex', 'grab', 'mov')."
        )
        lines.append("Synonyms: examine = look at, grab = take, read/pull = use.")
        return CommandResult(text="\n".join(lines))

    def cmd_history(self, argument: str) -> CommandResult:
        """Handle ``history``: print the last ten recorded events."""
        entries = self.state.recent_history(HISTORY_LENGTH)
        if not entries:
            return CommandResult(text="Nothing has happened yet.")
        lines = [f"Last {len(entries)} event(s):"]
        lines.extend(f"{number:>3}. {_summarise(text)}" for number, text in entries)
        return CommandResult(text="\n".join(lines))

    def cmd_quit(self, argument: str) -> CommandResult:
        """Handle ``quit``: end the game gracefully."""
        return CommandResult(text=self.epilogue(), quit=True)


# =========================================================================== #
#  World authoring: dynamic descriptions and item callbacks                 #
# =========================================================================== #


def _library_description(state: GameState) -> str:
    """Describe the library; the prose changes once the lever has been pulled."""
    if state.has_flag(FLAG_SECRET_PASSAGE):
        return (
            "Towering shelves lean inward like old men. The vast bookshelf has "
            "rolled aside, breathing cold air into the room and revealing a "
            "narrow passage that runs west into darkness. The gap beside the "
            "shelves still leads south, back to the entrance hall."
        )
    return (
        "Towering shelves lean inward like old men. A single vast bookshelf "
        "dominates the western wall, so heavy that it seems to block the whole "
        "room -- though a narrow gap beside it leads south, back to the "
        "entrance hall. Dust hangs in the air, undisturbed for a century."
    )


def _armory_description(state: GameState) -> str:
    """Describe the armory; the prose changes once the torch has been taken."""
    text = (
        "Racks of rusted halberds line the walls, and a suit of empty armour "
        "stands at attention. A heavy oak door to the north is banded with "
        "iron and locked fast."
    )
    if state.has_flag(FLAG_ARMORY_LIT):
        text += (
            "\nYour torch throws flickering light across the steel, and the "
            "empty armour seems to turn to watch you."
        )
    return text


def _pull_lever(engine: GameEngine) -> Optional[str]:
    """Callback for the lever: permanently open the secret passage west."""
    if engine.state.has_flag(FLAG_SECRET_PASSAGE):
        return "The lever is already all the way over. The passage stands open."
    engine.state.set_flag(FLAG_SECRET_PASSAGE, True)
    return (
        "You grip the cold iron and haul the lever down.\n"
        "Somewhere inside the wall, stone grinds against stone. The vast "
        "bookshelf shifts an inch, then a foot, then slides aside with a rush "
        "of ancient air -- revealing a narrow passage leading west."
    )


def _grab_torch(engine: GameEngine) -> Optional[str]:
    """Callback for the torch: light the armory (and change its description)."""
    engine.state.set_flag(FLAG_ARMORY_LIT, True)
    return "You snatch up the torch. It shakes loose flickers of light across the rusted steel."


def _read_scroll(engine: GameEngine) -> Optional[str]:
    """Callback for the ancient scroll: reveal the secret ending."""
    engine.state.set_flag(FLAG_WON, True)
    return (
        "You break the rotten ribbon and unroll the brittle vellum.\n\n"
        "    \"To the one who reads this:\n"
        "     the dungeon was never a prison.\n"
        "     It was a library that forgot how to be read.\n"
        "     You found the lever, the light and the words.\n"
        "     The gates are open. Walk out into the morning.\"\n\n"
        "The ink glows briefly, then settles. Far above you a door you never "
        "opened swings wide, and daylight spills down the stair."
    )


def _build_items() -> List[Item]:
    """Create every item in the dungeon."""
    return [
        Item(
            item_id="rusted_key",
            name="rusted key",
            description=(
                "A small iron key, orange with rust. The teeth are worn but it "
                "clearly still fits *something*. It is warm, which is worrying."
            ),
            on_use=lambda engine: (
                "The rusted key is small and useless in a bare hand. "
                "It wants a keyhole."
            ),
        ),
        Item(
            item_id="lever",
            name="lever",
            description=(
                "A heavy iron lever set into the wall on a rusted hinge, stiff "
                "with age. It looks less like a handle and more like an "
                "invitation."
            ),
            on_use=_pull_lever,
        ),
        Item(
            item_id="torch",
            name="torch",
            description=(
                "A pitch-soaked torch, dry enough to light after a century in "
                "the dark. It would make an excellent prying bar too."
            ),
            on_take=_grab_torch,
            on_use=lambda engine: "The torch sputters, flares, and refuses to die.",
        ),
        Item(
            item_id="golden_coin",
            name="golden coin",
            description=(
                "A golden coin stamped with the profile of a king nobody "
                "remembers. It is worth a fortune and exactly nothing here: "
                "you could buy a kingdom, but not a way out."
            ),
            on_use=lambda engine: (
                "You weigh the coin in your palm. It is worth a kingdom and "
                "cannot buy so much as a sandwich."
            ),
        ),
        Item(
            item_id="ancient_scroll",
            name="ancient scroll",
            description=(
                "A scroll of brittle vellum tied with a rotten ribbon. The ink "
                "is faded but legible, and it is waiting to be read."
            ),
            on_use=_read_scroll,
        ),
        Item(
            item_id="inscription",
            name="riddle inscription",
            description=(
                "A single line of letters is chiselled into the bedrock, deep "
                "and confident:\n\n"
                "    \"THE HEAVIEST THING IN THIS ROOM IS NOT THE GOLD.\"\n\n"
                "Below it, in a later and shakier hand: (pull the lever)"
            ),
            takeable=False,
            untakeable_message=(
                "It is carved into the bedrock. Your pockets are not that "
                "ambitious."
            ),
            on_use=lambda engine: (
                "You trace the letters with a finger: \"THE HEAVIEST THING IN "
                "THIS ROOM IS NOT THE GOLD.\""
            ),
        ),
    ]


def build_dungeon() -> Tuple[Dict[str, Room], Dict[str, Item]]:
    """Create the *Small Dungeon* world.

    The layout::

        [secret] --west-- [library] --north-- [entrance] --south-- [garden]
                                        |
                                       east
                                        |
        [treasure] --north-- [armory] --+

    Returns:
        A ``(rooms, items)`` pair, both keyed by their ids.
    """
    items: Dict[str, Item] = {item.item_id: item for item in _build_items()}

    rooms: Dict[str, Room] = {
        room.room_id: room
        for room in (
            Room(
                room_id=START_ROOM,
                name="Entrance Hall",
                description=(
                    "Cold air drifts down a stairwell that vanishes into "
                    "blackness. Cracked tiles cover the floor and a toppled "
                    "stone bench is the only furniture. Someone has scratched "
                    "into the wall above it: \"THE LEVER REMEMBERS WHAT THE "
                    "BOOKS FORGOT.\""
                ),
                items=["rusted_key"],
            )
            .add_exit("north", "library")
            .add_exit("east", "armory")
            .add_exit("south", "garden"),
            Room(
                room_id="library",
                name="Library",
                description=_library_description,
                items=["lever"],
            )
            .add_exit("south", START_ROOM)
            .add_exit(
                "west",
                "secret_chamber",
                Door(
                    target="secret_chamber",
                    locked=True,
                    unlock_flag=FLAG_SECRET_PASSAGE,
                    locked_message=(
                        "The great bookshelf is bolted to the floor -- nothing "
                        "moves. There must be a mechanism somewhere in this "
                        "room."
                    ),
                ),
            ),
            Room(
                room_id="armory",
                name="Armory",
                description=_armory_description,
                items=["torch"],
            )
            .add_exit("west", START_ROOM)
            .add_exit(
                "north",
                "treasure_room",
                Door(
                    target="treasure_room",
                    locked=True,
                    requires_item="rusted_key",
                    locked_message=(
                        "The oak door is locked fast. The keyhole is small and "
                        "rusted shut -- you would need a key that fits."
                    ),
                    unlock_message=(
                        "You slide the rusted key into the lock. It fights, "
                        "grinds, then turns: the north door swings open."
                    ),
                ),
            ),
            Room(
                room_id="treasure_room",
                name="Treasure Room",
                description=(
                    "A vault of cold stone. Gold coins gl