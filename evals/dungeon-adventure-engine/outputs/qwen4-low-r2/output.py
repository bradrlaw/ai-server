#!/usr/bin/env python3
"""A small, dependency-free text adventure engine.

This module implements a complete mini text-adventure:

* ``Item``       - a thing the player can see, carry, drop and use.
* ``Room``       - a location with exits, items, scenery and optional locks.
* ``GameState``  - all mutable player/world state (room, inventory, flags...).
* ``GameEngine`` - input parsing, command routing, state mutation, output.
* ``build_dungeon`` - the "Small Dungeon" world definition.

There is no global mutable state: every piece of mutable data lives on a
``GameState`` or ``GameEngine`` instance, and every item effect receives the
state explicitly.

Only the Python standard library is used.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import (
    Callable,
    ClassVar,
    Dict,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

# --------------------------------------------------------------------------- #
# Output constants and helpers
# --------------------------------------------------------------------------- #

#: Total width of the banner and of the separator lines.
BANNER_WIDTH: int = 64

#: Printed between commands and their result.
SEPARATOR: str = "=" * BANNER_WIDTH

GOODBYE: str = (
    "You step back out into the daylight, pocket the dust, and leave.\n"
    "Thanks for playing THE SMALL DUNGEON. Goodbye!"
)

VICTORY_BANNER: str = "\n".join(
    [
        "",
        "*" * BANNER_WIDTH,
        "*** " + "S E C R E T   E N D I N G   U N L O C K E D".center(BANNER_WIDTH - 4) + " ***",
        "*" * BANNER_WIDTH,
        "",
        "You solved the Small Dungeon. The scroll's ending is yours to keep.",
        "Type 'quit' whenever you are ready to leave.",
        "",
        "*" * BANNER_WIDTH,
    ]
)


def _center(text: str, width: int = BANNER_WIDTH) -> str:
    """Return *text* centred inside a field of *width* characters."""
    return text.center(width)


def _border(char: str = "#") -> str:
    """Return a horizontal rule made of *char*."""
    return char + char * (BANNER_WIDTH - 2) + char


def _banner_line(text: str) -> str:
    """Return *text* wrapped in the banner's side rails."""
    return "#" + "  " + text.ljust(BANNER_WIDTH - 4) + "  " + "#"


def print_banner() -> None:
    """Print the styled ASCII title banner shown when the game starts."""
    print(_border())
    print(_banner_line(_center("T H E   S M A L L   D U N G E O N")))
    print(_banner_line(_center("~ a text adventure in six rooms ~")))
    print(_border("-"))
    print(_banner_line("Six rooms. Five curiosities. One secret ending."))
    print(_banner_line("Type 'help' if you get lost, 'quit' to leave."))
    print(_border())


def _strip_article(phrase: str) -> str:
    """Remove a leading English article from *phrase* ('the key' -> 'key')."""
    words = phrase.strip().lower().split()
    while words and words[0] in {"the", "a", "an", "some"}:
        words = words[1:]
    return " ".join(words)


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


class GameError(Exception):
    """Raised by a command handler when the requested action is impossible.

    The engine catches this and turns ``message`` into friendly player output,
    so handlers can simply raise instead of formatting error strings.
    """

    def __init__(self, message: str) -> None:
        """Store the player-facing *message*."""
        super().__init__(message)
        self.message: str = "** " + message


# --------------------------------------------------------------------------- #
# Items
# --------------------------------------------------------------------------- #

#: Signature of an item's ``on_use`` hook.  It mutates the game state and may
#: return a message for the engine to print (``None`` means "say nothing").
UseCallback = Callable[["GameState"], Optional[str]]


@dataclass
class Item:
    """A tangible object in the world.

    Attributes:
        item_id: Unique identifier used by rooms, inventory and flags.
        name: Display name.
        description: Text shown by ``look at <item>``.
        aliases: Alternative words that resolve to this item.
        portable: ``False`` for scenery that cannot be picked up.
        on_use: Optional callback invoked by the ``use`` command.
    """

    item_id: str
    name: str
    description: str
    aliases: Tuple[str, ...] = ()
    portable: bool = True
    on_use: Optional[UseCallback] = None

    def search_terms(self) -> Tuple[str, ...]:
        """Return every string that may be used to refer to this item."""
        return (
            self.name.lower(),
            self.item_id.replace("_", " "),
            *(alias.lower() for alias in self.aliases),
        )

    def matches(self, phrase: str) -> bool:
        """Return ``True`` if *phrase* plausibly refers to this item.

        Matching is deliberately forgiving: exact, prefix ("tor" -> torch) and
        substring ("golden" -> golden coin) all count.
        """
        phrase = _strip_article(phrase)
        if not phrase:
            return False
        return any(
            term == phrase or term.startswith(phrase) or phrase in term
            for term in self.search_terms()
        )

    def describe(self) -> str:
        """Return the item's description."""
        return self.description


# --------------------------------------------------------------------------- #
# Locks and rooms
# --------------------------------------------------------------------------- #


@dataclass
class Lock:
    """A door that stays shut until a condition is satisfied.

    Attributes:
        unlock_flag: Flag that means "this door is open".
        required_item: Item the engine auto-consumes when the player tries the
            door while carrying it (may be ``None``).
        required_flag: Flag that must already be set (e.g. a lever pulled).
        locked_message: Explanation shown when the door cannot be opened.
        unlock_message: Flavour text shown when the door opens.
    """

    unlock_flag: str
    required_item: Optional[str] = None
    required_flag: Optional[str] = None
    locked_message: str = "It is locked."
    unlock_message: str = "The lock clicks open."

    def is_locked(self, state: "GameState") -> bool:
        """Return ``True`` while the door is still shut."""
        if state.has_flag(self.unlock_flag):
            return False
        if self.required_flag is not None:
            return not state.has_flag(self.required_flag)
        return True


Description = Union[str, Callable[["GameState"], str]]


@dataclass
class Room:
    """A location in the dungeon.

    Attributes:
        room_id: Unique identifier used by exits.
        name: Display name.
        description: Static text, or a callable taking the state and returning
            text (used for rooms whose description changes during play).
        exits: Mapping of direction -> destination ``room_id``.
        items: Ids of items currently lying in the room.
        locks: Mapping of direction -> ``Lock`` for guarded exits.
        features: Non-collectable scenery the player may ``look at``.
    """

    room_id: str
    name: str
    description: Description
    exits: Dict[str, str] = field(default_factory=dict)
    items: List[str] = field(default_factory=list)
    locks: Dict[str, Lock] = field(default_factory=dict)
    features: Dict[str, str] = field(default_factory=dict)

    def get_description(self, state: "GameState") -> str:
        """Return this room's description resolved against *state*."""
        if callable(self.description):
            return str(self.description(state))
        return self.description

    def exit_directions(self) -> Tuple[str, ...]:
        """Return the sorted directions that lead out of this room."""
        return tuple(sorted(self.exits))


# --------------------------------------------------------------------------- #
# Game state
# --------------------------------------------------------------------------- #


class GameState:
    """All mutable data about the current play-through.

    The state is intentionally dumb: it stores facts and never prints.
    """

    def __init__(self, current_room: str) -> None:
        """Start a game in *current_room* with an empty inventory."""
        self.current_room: str = current_room
        self.inventory: List[str] = []
        self.visited: Set[str] = {current_room}
        self.flags: Dict[str, bool] = {}
        self.history: List[str] = []

    # -- flags ------------------------------------------------------------- #

    def has_flag(self, name: str) -> bool:
        """Return ``True`` if *name* has been set to ``True``."""
        return bool(self.flags.get(name, False))

    def set_flag(self, name: str, value: bool = True) -> bool:
        """Set *name* to *value*; return ``True`` if this is a new fact."""
        changed = not self.flags.get(name, False) and value
        self.flags[name] = value
        return changed

    # -- inventory --------------------------------------------------------- #

    def has_item(self, item_id: str) -> bool:
        """Return ``True`` if the player is carrying *item_id*."""
        return item_id in self.inventory

    def add_item(self, item_id: str) -> None:
        """Put *item_id* into the inventory (idempotent)."""
        if item_id not in self.inventory:
            self.inventory.append(item_id)

    def remove_item(self, item_id: str) -> bool:
        """Remove *item_id* from the inventory; ``False`` if not carried."""
        if item_id in self.inventory:
            self.inventory.remove(item_id)
            return True
        return False

    # -- world ------------------------------------------------------------- #

    def mark_visited(self, room_id: str) -> bool:
        """Record a visit; return ``True`` the first time only."""
        if room_id in self.visited:
            return False
        self.visited.add(room_id)
        return True

    # -- history ----------------------------------------------------------- #

    def record(self, message: str) -> None:
        """Append *message* to the numbered event history."""
        self.history.append(f"{len(self.history) + 1:03d}. {message}")

    def recent_history(self, count: int = 10) -> List[str]:
        """Return the last *count* history entries."""
        return self.history[-count:]


# --------------------------------------------------------------------------- #
# World: the Small Dungeon
# --------------------------------------------------------------------------- #


def _pull_lever(state: GameState) -> Optional[str]:
    """Item hook: pulling the library lever opens the secret passage."""
    if state.has_flag("lever_pulled"):
        return "The lever is already jammed down. The passage west stands open."
    state.set_flag("lever_pulled")
    state.set_flag("library_passage_open")
    return (
        "You grip the cold iron lever and heave. Grit rains down, something "
        "enormous grinds across the flagstones, and the great bookshelf slides "
        "a foot aside - revealing a narrow passage west into cool darkness."
    )


def _read_scroll(state: GameState) -> Optional[str]:
    """Item hook: reading the ancient scroll wins the game."""
    if state.has_flag("won"):
        return "You already know what the scroll says. Knowing does not shorten it."
    state.set_flag("won")
    return (
        "You break the brittle seal and unroll the ancient scroll. The ink is "
        "faded but the words are not:\n\n"
        "    'To the one who found the hidden room: the dungeon was never a "
        "prison. It was a question, and you answered it by being curious. "
        "Take the scroll. Take the ending. Walk out a winner.'\n\n"
        "The chamber seems warmer now. You have found the secret ending."
    )


def _fiddle_key(state: GameState) -> Optional[str]:
    """Item hook: the key is normally used automatically at the door."""
    return (
        "You turn the rusted key over in your fingers. It is small, mean and "
        "clearly too rusty for a modern lock - but somewhere in this dungeon "
        "there is a door that is still waiting for it."
    )


def _wave_torch(state: GameState) -> Optional[str]:
    """Item hook: pure flavour for the torch."""
    return (
        "You flourish the torch. The flame flares white, briefly showing you "
        "everything, then settles back into its usual nervous flicker."
    )


def _toss_coin(state: GameState) -> Optional[str]:
    """Item hook: pure flavour for the golden coin."""
    return (
        "You toss the golden coin and catch it. It lands warm in your palm, "
        "as though it had been carefully considering your options."
    )


def _library_description(state: GameState) -> str:
    """Library description; changes once the bookshelf has been moved."""
    base = (
        "A long library. Shelves lean inward like conspirators, and the air "
        "tastes of paper and candle-wax. A vast, dust-caked bookshelf "
        "dominates the western wall, bolted fast to the floor."
    )
    if state.has_flag("lever_pulled"):
        return (
            base
            + "\n\nThe bookshelf has been dragged aside. Behind it yawns a "
            "narrow passage west, and cold air breathes out of it."
        )
    return base


def _armory_description(state: GameState) -> str:
    """Armory description; mentions flickering light once the torch is held."""
    base = (
        "An armory stripped bare centuries ago. Empty weapon racks, a "
        "shattered shield, and a floor gritty with rust. To the north stands "
        "a heavy iron door, banded and studded - and it is locked."
    )
    if state.has_item("torch"):
        return (
            base
            + "\n\nYour torch spits and flickers; the flickering light crawls "
            "over the empty racks, and for a moment every shadow looks "
            "extremely occupied."
        )
    return base


def build_dungeon() -> Tuple[Dict[str, Room], Dict[str, Item]]:
    """Construct the Small Dungeon.

    Returns:
        A ``(rooms, items)`` pair of registries keyed by id.
    """
    items: Dict[str, Item] = {
        "rusted_key": Item(
            item_id="rusted_key",
            name="rusted key",
            description=(
                "A rusted key, its teeth chewed up by decades of damp. It "
                "smells of iron and old rain."
            ),
            aliases=("key", "rusted key", "iron key"),
            on_use=_fiddle_key,
        ),
        "lever": Item(
            item_id="lever",
            name="lever",
            description=(
                "A heavy iron lever on a brass plate, loose enough to move "
                "and heavy enough to mean something."
            ),
            aliases=("lever", "handle", "switch", "iron lever"),
            on_use=_pull_lever,
        ),
        "torch": Item(
            item_id="torch",
            name="torch",
            description=(
                "A pitch-soaked torch. Its flame gutters but never dies, "
                "casting long, nervous shadows."
            ),
            aliases=("torch", "light", "flame", "pitch torch"),
            on_use=_wave_torch,
        ),
        "golden_coin": Item(
            item_id="golden_coin",
            name="golden coin",
            description=(
                "A golden coin stamped with the profile of a king nobody "
                "remembers. It is oddly warm, and it hums faintly against "
                "your palm. Spending it, you suspect, would be a terrible idea."
            ),
            aliases=("coin", "gold", "golden coin", "gold coin"),
            on_use=_toss_coin,
        ),
        "ancient_scroll": Item(
            item_id="ancient_scroll",
            name="ancient scroll",
            description=(
                "An ancient scroll tied with a blackened ribbon. The vellum "
                "is dry as bread, but the writing inside is very much alive."
            ),
            aliases=("scroll", "ancient scroll", "parchment", "document"),
            on_use=_read_scroll,
        ),
    }

    rooms: Dict[str, Room] = {
        "entrance": Room(
            room_id="entrance",
            name="Entrance Hall",
            description=(
                "The Entrance Hall of the Small Dungeon. Dust motes drift in "
                "a grey shaft of light from nowhere at all. Cracked flagstones "
                "underfoot; a cold draught that smells of old stone. A doorway "
                "leads north to a library and east to an armory, and a "
                "crumbling step drops south to daylight."
            ),
            # The garden sits south of the hall, so the hall gains a south exit.
            exits={"north": "library", "east": "armory", "south": "garden"},
            items=["rusted_key"],
            features={
                "draught": "A cold draught combs through the hall, carrying the "
                           "faint smell of cut grass from somewhere below.",
            },
        ),
        "library": Room(
            room_id="library",
            name="Library",
            description=_library_description,
            exits={"south": "entrance", "west": "secret"},
            items=["lever"],
            locks={
                "west": Lock(
                    unlock_flag="library_passage_open",
                    required_flag="lever_pulled",
                    locked_message=(
                        "The bookshelf blocks the western wall. It is bolted to "
                        "the floor and it is not moving by force - but there "
                        "might be something in this room that could shift it."
                    ),
                    unlock_message="The passage west gapes, dark and cool.",
                ),
            },
            features={
                "bookshelf": "A towering bookshelf of mouldering almanacs. The "
                             "spines are all dates; the shelf itself is scuffed "
                             "along one side, as though it has been dragged "
                             "before.",
                "shelves": "Ten thousand books, and every single title is "
                           "about weather.",
            },
        ),
        "armory": Room(
            room_id="armory",
            name="Armory",
            description=_armory_description,
            exits={"west": "entrance", "north": "treasure"},
            items=["torch"],
            locks={
                "north": Lock(
                    unlock_flag="armory_door_open",
                    required_item="rusted_key",
                    locked_message=(
                        "The iron door to the north is locked fast. The keyhole "
                        "is crusted with rust - you will need a key."
                    ),
                    unlock_message=(
                        "The rusted key turns with a long shriek of protest, "
                        "and the iron door swings open to the north."
                    ),
                ),
            },
            features={
                "racks": "Empty weapon racks, dusty outlines where swords used "
                         "to hang.",
                "door": "Banded iron, studded with black rivets. The lock is "
                        "old, stubborn, and clearly fond of its job.",
            },
        ),
        "treasure": Room(
            room_id="treasure",
            name="Treasure Room",
            description=(
                "A small vaulted chamber. Gold-light seems to live in the "
                "corners even though there is no source for it. A single "
                "inscription is chiselled into the far wall."
            ),
            exits={"south": "armory"},
            items=["golden_coin"],
            features={
                "inscription": (
                    "'I have cities, but no houses. Forests, but no trees. "
                    "Water, but no fish.'\n"
                    "        A smaller line has been scratched underneath: "
                    "(a map, perhaps. or silence. the dungeon declines to say.)"
                ),
                "riddle": (
                    "'I have cities, but no houses. Forests, but no trees. "
                    "Water, but no fish.'\n"
                    "        A smaller line has been scratched underneath: "
                    "(a map, perhaps. or silence. the dungeon declines to say.)"
                ),
            },
        ),
        "secret": Room(
            room_id="secret",
            name="Secret Chamber",
            description=(
                "A secret chamber, untouched for centuries. A stone plinth "
                "stands at the centre, and on the plinth rests a single scroll."
            ),
            exits={"east": "library"},
            items=["ancient_scroll"],
            features={
                "plinth": "A plain stone plinth, worn smooth by nobody at all.",
            },
        ),
        "garden": Room(
            room_id="garden",
            name="Garden",
            description=(
                "A peaceful clearing where the dungeon gave up. Grass has "
                "cracked the flagstones into good shapes. Pale sky above, "
                "birds somewhere, no monsters at all.\n\n"
                "A quiet voice, in your own head, says: \"You've found peace.\""
            ),
            exits={"north": "entrance"},
            features={
                "grass": "Stubborn grass, pushing through stone with no "
                         "interest in your quest.",
            },
        ),
    }

    return rooms, items


#: Room the player starts in.
START_ROOM: str = "entrance"


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #


class GameEngine:
    """Parses player input, routes commands, updates state, formats output."""

    #: Canonical command -> help line.
    HELP: ClassVar[Dict[str, str]] = {
        "look": "look | look at <thing>   describe the room or examine something",
        "go": "go <direction>             move (n / s / e / w also work)",
        "take": "take <item>              pick an item up",
        "drop": "drop <item>              leave an item behind",
        "inventory": "inventory             list what you are carrying",
        "use": "use <item>               activate an item you are carrying",
        "history": "history               show the last ten events",
        "help": "help                    show this list of commands",
        "quit": "quit                    leave the dungeon gracefully",
    }

    #: Synonyms and abbreviations mapped onto canonical commands.
    ALIASES: ClassVar[Dict[str, str]] = {
        "i": "inventory",
        "inv": "inventory",
        "bag": "inventory",
        "l": "look",
        "x": "look at",
        "examine": "look at",
        "inspect": "look at",
        "read": "look at",
        "study": "look at",
        "go": "go",
        "walk": "go",
        "move": "go",
        "travel": "go",
        "head": "go",
        "grab": "take",
        "get": "take",
        "pick": "take",
        "take": "take",
        "leave": "drop",
        "put": "drop",
        "drop": "drop",
        "use": "use",
        "apply": "use",
        "pull": "use",
        "history": "history",
        "log": "history",
        "help": "help",
        "?": "help",
        "quit": "quit",
        "exit": "quit",
        "q": "quit",
    }

    #: Multi-word verb phrases resolved before the first token is used.
    PHRASE_ALIASES: ClassVar[Dict[str, str]] = {
        "pick up": "take",
        "look at": "look at",
        "look around": "look",
        "go to": "go",
        "move to": "go",
    }

    #: Canonical directions.
    DIRECTIONS: ClassVar[Tuple[str, ...]] = ("north", "south", "east", "west")

    #: Single-letter direction abbreviations.
    DIRECTION_ABBREV: ClassVar[Dict[str, str]] = {
        "n": "north",
        "s": "south",
        "e": "east",
        "w": "west",
    }

    def __init__(
        self,
        rooms: Dict[str, Room],
        items: Dict[str, Item],
        state: Optional[GameState] = None,
    ) -> None:
        """Bind a world (*rooms*, *items*) to a *state* (created if omitted)."""
        self.rooms: Dict[str, Room] = rooms
        self.items: Dict[str, Item] = items
        self.state: GameState = state if state is not None else GameState(START_ROOM)
        self._should_quit: bool = False
        self._ending_shown: bool = False
        #: command -> handler bound at construction time.
        self._handlers: Dict[str, Callable[[str], str]] = {
            "look": self.cmd_look,
            "go": self.cmd_go,
            "take": self.cmd_take,
            "drop": self.cmd_drop,
            "inventory": self.cmd_inventory,
            "use": self.cmd_use,
            "history": self.cmd_history,
            "help": self.cmd_help,
            "quit": self.cmd_quit,
        }

    # -- public API -------------------------------------------------------- #

    def run(self) -> None:
        """Run the read-eval-print loop until the player quits or ends input."""
        while True:
            try:
                line = input("> ")
            except (EOFError, KeyboardInterrupt):
                print()
                print(GOODBYE)
                return
            if not self.dispatch(line):
                return

    def dispatch(self, raw_line: str) -> bool:
        """Execute one line of input.

        Returns:
            ``False`` when the game should stop, ``True`` otherwise.
        """
        text = " ".join(raw_line.split())
        if not text:
            return True

        self.state.record(f"> {text}")
        try:
            output = self._execute(text)
        except GameError as error:
            output = error.message

        self._output(output)
        self.state.record(output.splitlines()[0] if output else "...")

        if self.state.has_flag("won") and not self._ending_shown:
            self._ending_shown = True
            self._output(VICTORY_BANNER)

        return not self._should_quit

    # -- output ------------------------------------------------------------ #

    @staticmethod
    def _output(text: str) -> None:
        """Print a separator followed by *text*."""
        print(SEPARATOR)
        print(text)

    # -- parsing ------------------------------------------------------------ #

    def _execute(self, text: str) -> str:
        """Resolve *text* to a command and run its handler."""
        verb, rest = self._split(text)
        command = self._resolve_command(verb)
        if command is None:
            raise GameError(
                f"You can't '{verb}' here. Type 'help' for a list of commands."
            )
        return self._handlers[command](rest)

    @staticmethod
    def _split(text: str) -> Tuple[str, str]:
        """Split *text* into a (verb, argument) pair, honouring phrase aliases."""
        lowered = text.lower()
        for phrase, canonical in GameEngine.PHRASE_ALIASES.items():
            if lowered.startswith(phrase):
                return canonical, text[len(phrase):].strip()
        parts = text.split(None, 1)
        verb = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""
        return verb, rest

    def _resolve_command(self, verb: str) -> Optional[str]:
        """Map a raw verb to a canonical command via aliases and prefixes."""
        verb = self.ALIASES.get(verb, verb)
        if verb in self.HELP:
            return verb

        candidates = {name for name in self.HELP if name.startswith(verb)}
        if len(candidates) == 1:
            return next(iter(candidates))
        if len(candidates) > 1:
            raise GameError(
                f"'{verb}' is ambiguous: did you mean "
                f"{', '.join(sorted(candidates))}?"
            )
        return None

    def _resolve_direction(self, token: str) -> Optional[str]:
        """Map a token to a canonical direction, or ``None``."""
        token = token.strip().lower()
        if not token:
            return None
        if token in GameEngine.DIRECTIONS:
            return token
        if token in GameEngine.DIRECTION_ABBREV:
            return GameEngine.DIRECTION_ABBREV[token]

        prefixed = [d for d in GameEngine.DIRECTIONS if d.startswith(token)]
        if len(prefixed) == 1:
            return prefixed[0]

        abbrevs = {
            GameEngine.DIRECTION_ABBREV[a]
            for a in GameEngine.DIRECTION_ABBREV
            if a.startswith(token)
        }
        if len(abbrevs) == 1:
            return next(iter(abbrevs))
        return None

    def _resolve_item(
        self, phrase: str, candidates: Sequence[Item], scope: str
    ) -> Item:
        """Return the unique item matching *phrase* among *candidates*.

        Raises:
            GameError: if nothing matches, or several things match.
        """
        phrase = _strip_article(phrase)
        if not phrase:
            raise GameError(f"You have to say what you want to {scope}.")

        exact = [item for item in candidates if item.matches(phrase)]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            names = " or ".join(item.name for item in exact)
            raise GameError(f"Do you mean the {names}?")
        raise GameError(f"You see no {phrase} {scope}.")

    # -- state helpers ------------------------------------------------------ #

    def current_room(self) -> Room:
        """Return the ``Room`` object the player is standing in."""
        room = self.rooms.get(self.state.current_room)
        if room is None:  # pragma: no cover - defensive, world is static
            raise GameError("The dungeon has mislaid this room.")
        return room

    def _room_items(self) -> List[Item]:
        """Return the items lying in the current room."""
        room = self.current_room()
        return [self.items[item_id] for item_id in room.items if item_id in self.items]

    def _carried_items(self) -> List[Item]:
        """Return the items in the player's inventory."""
        return [self.items[i] for i in self.state.inventory if i in self.items]

    def _describe_room(self) -> str:
        """Build the full text block for the current room."""
        room = self.current_room()
        lines: List[str] = [room.name.upper(), "", room.get_description(self.state)]

        exits = room.exit_directions()
        if exits:
            lines.append("")
            lines.append("Exits: " + ", ".join(exits))

        visible = self._room_items()
        if visible:
            lines.append("You can see: " + ", ".join(item.name for item in visible))
        else:
            lines.append("There is nothing here worth taking.")

        if room.features:
            lines.append("You also notice: " + ", ".join(sorted(room.features)))
        return "\n".join(lines)

    # -- command handlers --------------------------------------------------- #

    def cmd_look(self, rest: str) -> str:
        """Handle ``look`` and ``look at <thing>``."""
        rest = rest.strip()
        lowered = rest.lower()
        if lowered.startswith("at "):
            return self.cmd_look_at(rest[3:])
        if lowered in {"", "around", "about", "room", "here"}:
            return self._describe_room()
        # "look bookshelf" is treated as "look at bookshelf".
        return self.cmd_look_at(rest)

    def cmd_look_at(self, rest: str) -> str:
        """Handle ``look at <item>`` for items and scenery alike."""
        phrase = _strip_article(rest)
        if not phrase:
            raise GameError("Look at what?")

        room = self.current_room()
        candidates: List[Item] = self._room_items() + self._carried_items()
        for item in candidates:
            if item.matches(phrase):
                return f"{item.name.capitalize()}: {item.describe()}"

        for name, text in sorted(room.features.items()):
            if name.startswith(phrase) or phrase in name:
                return f"{name.capitalize()}: {text}"

        raise GameError(f"You see no '{phrase}' here to look at.")

    def cmd_go(self, rest: str) -> str:
        """Handle ``go <direction>`` including locked doors."""
        direction = self._resolve_direction(rest)
        if direction is None:
            raise GameError(
                "Go where? Try one of: " + ", ".join(GameEngine.DIRECTIONS) + "."
            )

        room = self.current_room()
        target = room.exits.get(direction)
        if target is None:
            raise GameError(f"There is no way {direction} from here.")

        prefix = ""
        lock = room.locks.get(direction)
        if lock is not None and lock.is_locked(self.state):
            if lock.required_item and self.state.has_item(lock.required_item):
                # Auto-use the required item: the key opens the door.
                self.state.set_flag(lock.unlock_flag)
                prefix = lock.unlock_message + "\n\n"
            else:
                raise GameError(lock.locked_message)

        self.state.current_room = target
        newly_visited = self.state.mark_visited(target)
        arrival = "You arrive at" if newly_visited else "You return to"
        return prefix + f"You go {direction}.\n\n{arrival}:\n\n" + self._describe_room()

    def cmd_take(self, rest: str) -> str:
        """Handle ``take <item>``."""
        room = self.current_room()
        item = self._resolve_item(rest, self._room_items(), "take")
        if not item.portable:
            raise GameError(f"The {item.name} is far too heavy to carry.")
        room.items.remove(item.item_id)
        self.state.add_item(item.item_id)
        return f"You take the {item.name}."

    def cmd_drop(self, rest: str) -> str:
        """Handle ``drop <item>``."""
        item = self._resolve_item(rest, self._carried_items(), "drop")
        if not self.state.remove_item(item.item_id):  # pragma: no cover
            raise GameError(f"You are not carrying a {item.name}.")
        room = self.current_room()
        if item.item_id not in room.items:
            room.items.append(item.item_id)
        return f"You drop the {item.name}."

    def cmd_inventory(self, rest: str) -> str:
        """Handle ``inventory`` / ``i``."""
        carried = self._carried_items()
        if not carried:
            return "You are carrying nothing but lint and optimism."
        lines = ["You are carrying:"]
        lines.extend(f"  - {item.name}" for item in carried)
        return "\n".join(lines)

    def cmd_use(self, rest: str) -> str:
        """Handle ``use <item>`` by invoking the item's ``on_use`` hook."""
        item = self._resolve_item(rest, self._carried_items(), "use")
        if item.on_use is None:
            return (
                f"You turn the {item.name} over in your hands. "
                "Nothing obvious happens."
            )
        message = item.on_use(self.state)
        return message or f"You use the {item.name}. Nothing happens."

    def cmd_history(self, rest: str) -> str:
        """Handle ``history`` - the last ten recorded events."""
        entries = self.state.recent_history(10)
        if not entries:
            return "There is nothing in the history yet."
        return "Recent events:\n" + "\n".join(entries)

    def cmd_help(self, rest: str) -> str:
        """Handle ``help``."""
        lines = ["Available commands:", ""]
        lines.extend(f"  {text}" for text in self.HELP.values())
        lines.append("")
        lines.append("Directions: north, south, east, west (or n, s, e, w).")
        lines.append("Synonyms: examine = look at, grab = take, inv = inventory.")
        return "\n".join(lines)

    def cmd_quit(self, rest: str) -> str:
        """Handle ``quit``."""
        self._should_quit = True
        return GOODBYE


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main() -> int:
    """Build the dungeon, print the banner, and play."""
    rooms, items = build_dungeon()
    engine = GameEngine(rooms=rooms, items=items, state=GameState(START_ROOM))
    print_banner()
    engine.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
