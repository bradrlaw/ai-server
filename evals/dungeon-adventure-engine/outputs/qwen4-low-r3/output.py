#!/usr/bin/env python3
"""
The Small Dungeon -- a tiny, dependency-free text adventure engine.

The module is organised in four layers:

    1. Data model      -- ``Item``, ``Door``, ``Room``, ``GameState``
    2. Content         -- ``build_dungeon()`` (a pure factory function)
    3. Engine          -- ``GameEngine`` (parsing, routing, rendering)
    4. Entry point     -- ``main()`` / ``__main__`` block

There is no global mutable state: every piece of mutable data lives on a
``GameState`` instance owned by a ``GameEngine`` instance.

Only the Python standard library is used.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

SEPARATOR: str = "-" * 62

BANNER: str = r"""
==============================================================
    ____  _    _    _     _   _   ___  ____
   / ___|| |  / \  | |   | | | | / _ \|  _ \
   \___ \| | / _ \ | |   | | | || | | | |_) |
    ___) | |/ ___ \| |___| |_| || |_| |  _ <
   |____/|_/_/   \_\_____| \___/ \___/|_| \_\

              ~  A  S m a l l  D u n g e o n  ~
==============================================================
"""

FAREWELL: str = "You step back into the sunlight. Farewell, adventurer!"

# An item's behaviour hook: it receives the engine and the state so it can
# mutate the world (set flags, unlock doors, print flavour text, ...).
UseEffect = Callable[["GameEngine", "GameState"], None]


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


@dataclass
class Item:
    """A discrete, interactable object in the world.

    Attributes:
        id:          Unique machine-readable identifier.
        name:        Human readable name shown to the player.
        description: Text shown by ``look at <item>`` / ``examine <item>``.
        portable:    ``False`` for scenery (walls, inscriptions, ...).
        on_use:      Optional callback invoked by ``use <item>``.
        on_take:     Optional callback invoked when the player picks it up.
    """

    id: str
    name: str
    description: str
    portable: bool = True
    on_use: Optional[UseEffect] = None
    on_take: Optional[UseEffect] = None

    def describe(self) -> str:
        """Return the item's description text."""
        return self.description


@dataclass
class Door:
    """A directional connection that may be locked.

    A door may require either an item in the player's inventory (the key is
    consumed automatically when the player tries to pass) or a world flag
    (e.g. a lever that has already been pulled).
    """

    direction: str
    target_room_id: str
    locked: bool = False
    required_item: Optional[str] = None
    required_flag: Optional[str] = None
    locked_message: str = "The way is blocked."

    def requirement_hint(self) -> str:
        """Return a sentence describing what the door still needs."""
        if self.required_item:
            return f"You will need the {self.required_item.replace('_', ' ')}."
        if self.required_flag:
            return "Something in this room must change first."
        return "It will not open."


@dataclass
class Room:
    """A location in the dungeon.

    Attributes:
        id:          Unique machine-readable identifier.
        name:        Human readable room title.
        description: Either static text, or a callable taking the current
                     ``GameState`` and returning dynamic text.
        exits:       Mapping of direction -> target room id.
        items:       Ids of items currently lying in the room.
        doors:       Mapping of direction -> ``Door`` (only for exits that
                     are not plain open archways).
    """

    id: str
    name: str
    description: Union[str, Callable[[GameState], str]]
    exits: Dict[str, str] = field(default_factory=dict)
    items: List[str] = field(default_factory=list)
    doors: Dict[str, Door] = field(default_factory=dict)

    def describe(self, state: "GameState") -> str:
        """Return this room's description, resolving dynamic descriptions."""
        if callable(self.description):
            return self.description(state)
        return self.description

    def visible_items(self, items: Dict[str, Item]) -> List[Item]:
        """Return the items currently lying in this room."""
        return [items[item_id] for item_id in self.items if item_id in items]


@dataclass
class GameState:
    """All mutable game data: position, inventory, flags and history."""

    current_room_id: str
    inventory: List[str] = field(default_factory=list)
    visited: Set[str] = field(default_factory=set)
    flags: Dict[str, bool] = field(default_factory=dict)
    history: List[str] = field(default_factory=list)

    # -- queries ------------------------------------------------------------
    def has_item(self, item_id: str) -> bool:
        """Return ``True`` if the player is carrying ``item_id``."""
        return item_id in self.inventory

    def flag(self, name: str) -> bool:
        """Return a world flag, defaulting to ``False``."""
        return bool(self.flags.get(name, False))

    def set_flag(self, name: str, value: bool = True) -> None:
        """Set a world flag and remember the change in the history."""
        self.flags[name] = value
        self.record(f"Flag '{name}' = {value}")

    # -- history ------------------------------------------------------------
    def record(self, message: str) -> None:
        """Append a numbered event to the game history."""
        self.history.append(f"[{len(self.history):03d}] {message}")

    def recent_history(self, count: int = 10) -> List[str]:
        """Return the last ``count`` recorded events."""
        return self.history[-count:]


# --------------------------------------------------------------------------- #
# World content
# --------------------------------------------------------------------------- #


def build_dungeon() -> Tuple[Dict[str, Room], Dict[str, Item]]:
    """Construct "A Small Dungeon".

    This is a pure factory: it creates fresh objects on every call and keeps
    no module level state, so several independent games can run side by side.

    Returns:
        A tuple of (rooms by id, items by id).
    """

    # ------------------------------------------------------------------ #
    # Item behaviours
    # ------------------------------------------------------------------ #

    def use_rusted_key(engine: "GameEngine", state: GameState) -> None:
        """The key is a convenience item; using it directly gives a hint."""
        engine.output(
            "You turn the rusted key over in your fingers. It is small, cold and "
            "covered in orange flakes. Somewhere nearby there must be a lock that "
            "fits it -- try walking through a locked door while holding it."
        )

    def take_torch(engine: "GameEngine", state: GameState) -> None:
        """Picking up the torch lights the Armory (and the player's mood)."""
        state.set_flag("torch_taken")
        engine.output("You strike the torch on the wall and it catches. Warm light!")

    def use_torch(engine: "GameEngine", state: GameState) -> None:
        """Swinging the torch around is purely atmospheric."""
        state.set_flag("torch_lit")
        engine.output(
            "You wave the torch overhead. Shadows scuttle away, and for a moment "
            "the dungeon looks almost like a home."
        )

    def use_lever(engine: "GameEngine", state: GameState) -> None:
        """Pulling the library lever opens the secret passage for good."""
        if state.current_room_id != "library":
            engine.output("You are not holding the library's lever right now.")
            return
        if state.flag("lever_pulled"):
            engine.output("The lever is already down. The bookshelf is already moved.")
            return
        state.set_flag("lever_pulled")
        engine.output(
            "You grip the iron lever and haul it down. Gears grind somewhere inside "
            "the wall, and the great bookshelf rolls silently westward, revealing a "
            "narrow passage into darkness."
        )

    def use_scroll(engine: "GameEngine", state: GameState) -> None:
        """Reading the ancient scroll triggers the secret ending."""
        if state.flag("won"):
            engine.output("You have already read the scroll. Its words are in you now.")
            return
        state.set_flag("won")
        engine.output(
            "\nYou break the wax seal. The scroll is written in a language you "
            "somehow understand:\n\n"
            "    'The dungeon was never a prison. It was a library that had\n"
            "     forgotten how to read. You found the words. You are free.'\n"
        )
        engine.print_victory()

    def use_coin(engine: "GameEngine", state: GameState) -> None:
        """The golden coin is cosmetic, but it has opinions."""
        engine.output(
            "You toss the golden coin and catch it. It is worth exactly one "
            "compliment, and you have just spent it on yourself."
        )

    # ------------------------------------------------------------------ #
    # Items
    # ------------------------------------------------------------------ #

    items: Dict[str, Item] = {
        "rusted_key": Item(
            id="rusted_key",
            name="rusted key",
            description=(
                "A small iron key pitted with rust. The bow is shaped like a tiny "
                "skull, which is a bit rude for a key."
            ),
            on_use=use_rusted_key,
        ),
        "lever": Item(
            id="lever",
            name="iron lever",
            description=(
                "A heavy iron lever on a brass plate, mounted low on the wall behind "
                "the bookshelf. It is labelled, in faded ink: 'DO NOT PULL'."
            ),
            on_use=use_lever,
        ),
        "torch": Item(
            id="torch",
            name="torch",
            description=(
                "A pitch-soaked bundle of kindling wrapped in oilcloth. It is lit and "
                "burning merrily."
            ),
            on_take=take_torch,
            on_use=use_torch,
        ),
        "golden_coin": Item(
            id="golden_coin",
            name="golden coin",
            description=(
                "A flawless golden coin stamped with a sleeping dragon. It is worth "
                "treasure, or at least a very nice drink. It will not solve your "
                "problems, but it will make them expensive."
            ),
            on_use=use_coin,
        ),
        "inscription": Item(
            id="inscription",
            name="riddle inscription",
            description=(
                "Words are chiselled into the treasury floor:\n\n"
                "    'I have cities, but no houses. Forests, but no trees.\n"
                "     Water, but no fish. What am I?'\n\n"
                "Beneath it, in smaller letters: 'It is a map. Obviously.'"
            ),
            portable=False,
        ),
        "ancient_scroll": Item(
            id="ancient_scroll",
            name="ancient scroll",
            description=(
                "A scroll of pale vellum bound with a red wax seal. It hums very "
                "faintly, like a held note."
            ),
            on_use=use_scroll,
        ),
    }

    # ------------------------------------------------------------------ #
    # Rooms
    # ------------------------------------------------------------------ #

    def library_description(state: GameState) -> str:
        """The library changes once the bookshelf has been moved."""
        text = (
            "Towering shelves lean under a ceiling of cobwebs. The air smells of "
            "dust and dead punctuation."
        )
        if state.flag("lever_pulled"):
            text += (
                "\n\nThe great bookshelf has been dragged aside, baring a narrow "
                "secret passage to the west."
            )
        else:
            text += (
                "\n\nA massive bookshelf dominates the western wall. It looks far "
                "too heavy to shift by hand -- but there is an iron lever tucked "
                "behind it."
            )
        return text

    def armory_description(state: GameState) -> str:
        """The Armory gains flickering light once the torch is carried."""
        text = (
            "Racks of rusted halberds stand at attention. To the north, a banded "
            "iron door is firmly locked."
        )
        if state.has_item("torch"):
            text += "\n\nYour torch throws a flickering light across the dusty armour."
        elif state.flag("torch_taken"):
            text += "\n\nYou left your torch here; its flickering light crawls along the walls."
        else:
            text += "\n\nIt is very dark, and the dark is opinionated."
        return text

    rooms: Dict[str, Room] = {
        "entrance": Room(
            id="entrance",
            name="Entrance Hall",
            description=(
                "Cracked pillars flank a doorway that leaded you in -- or something "
                "like it. A thin draft breathes against your ankles."
            ),
            exits={"north": "library", "east": "armory", "south": "garden"},
            items=["rusted_key"],
        ),
        "library": Room(
            id="library",
            name="Library",
            description=library_description,
            exits={"south": "entrance", "west": "secret_chamber"},
            items=["lever"],
            doors={
                "west": Door(
                    direction="west",
                    target_room_id="secret_chamber",
                    locked=True,
                    required_flag="lever_pulled",
                    locked_message=(
                        "The bookshelf seals the western wall. You shove it, and the "
                        "bookshelf shoves back. There must be a mechanism somewhere "
                        "in this room."
                    ),
                ),
            },
        ),
        "armory": Room(
            id="armory",
            name="Armory",
            description=armory_description,
            exits={"west": "entrance", "north": "treasure_room"},
            items=["torch"],
            doors={
                "north": Door(
                    direction="north",
                    target_room_id="treasure_room",
                    locked=True,
                    required_item="rusted_key",
                    locked_message=(
                        "The iron door will not budge. A keyhole, rusted almost "
                        "shut, glints under your fingers."
                    ),
                ),
            },
        ),
        "treasure_room": Room(
            id="treasure_room",
            name="Treasure Room",
            description=(
                "Gold coins are scattered like confetti after a very rich party. "
                "An inscription is chiselled into the floor."
            ),
            exits={"south": "armory"},
            items=["golden_coin", "inscription"],
        ),
        "secret_chamber": Room(
            id="secret_chamber",
            name="Secret Chamber",
            description=(
                "A round stone room, untouched for centuries. A single scroll rests "
                "on a plinth of black glass."
            ),
            exits={"east": "library"},
            items=["ancient_scroll"],
        ),
        "garden": Room(
            id="garden",
            name="Garden",
            description=(
                "A sunlit clearing of moss and quiet birdsong, impossibly deep "
                "inside the dungeon.\n\nYou've found peace."
            ),
            exits={"north": "entrance"},
            items=[],
        ),
    }

    return rooms, items


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #


class GameEngine:
    """Parses player input, routes commands and renders output.

    The engine owns no game data of its own beyond the world definition and
    the output stream; all player-visible state lives on :class:`GameState`.
    """

    #: Canonical command names used for prefix matching.
    CANONICAL_COMMANDS: Tuple[str, ...] = (
        "look",
        "examine",
        "go",
        "move",
        "take",
        "drop",
        "inventory",
        "use",
        "help",
        "history",
        "quit",
    )

    #: Short forms and synonyms mapped onto canonical commands.
    COMMAND_ALIASES: Dict[str, str] = {
        "l": "look",
        "x": "examine",
        "ex": "examine",
        "inspect": "examine",
        "read": "examine",
        "grab": "take",
        "get": "take",
        "pick": "take",
        "leave": "drop",
        "i": "inventory",
        "inv": "inventory",
        "bag": "inventory",
        "q": "quit",
        "exit": "quit",
    }

    #: Direction short forms and synonyms.
    DIRECTION_ALIASES: Dict[str, str] = {
        "n": "north",
        "north": "north",
        "s": "south",
        "south": "south",
        "e": "east",
        "east": "east",
        "w": "west",
        "west": "west",
        "up": "up",
        "down": "down",
    }

    def __init__(
        self,
        rooms: Dict[str, Room],
        items: Dict[str, Item],
        state: GameState,
        stream=None,
    ) -> None:
        """
        Args:
            rooms:  World rooms keyed by id.
            items:  World items keyed by id.
            state:  The mutable game state to drive.
            stream: Output stream (defaults to ``sys.stdout``).
        """
        self.rooms: Dict[str, Room] = rooms
        self.items: Dict[str, Item] = items
        self.state: GameState = state
        self._stream = stream if stream is not None else sys.stdout
        self._running: bool = True

    # ------------------------------------------------------------------ #
    # Output helpers
    # ------------------------------------------------------------------ #

    def output(self, text: str, *, record: bool = True) -> None:
        """Print ``text`` and optionally record it in the game history."""
        self._stream.write(text.rstrip() + "\n")
        if record and text.strip():
            self.state.record(text.strip())

    def separator(self) -> None:
        """Print a visual separator between commands."""
        self._stream.write(SEPARATOR + "\n")

    def print_victory(self) -> None:
        """Print the victory banner for the secret ending."""
        self.output(
            "\n"
            "==============================================================\n"
            "                        V I C T O R Y\n"
            "==============================================================\n"
            "You read the ancient scroll and learned the secret of the\n"
            "dungeon. The walls soften into pages, the torches become\n"
            "candlelight, and the whole place sighs with relief.\n\n"
            "Thank you for playing The Small Dungeon.\n"
            "=============================================================="
        )

    # ------------------------------------------------------------------ #
    # Convenience accessors
    # ------------------------------------------------------------------ #

    def current_room(self) -> Room:
        """Return the room the player currently occupies."""
        return self.rooms[self.state.current_room_id]

    def item(self, item_id: str) -> Item:
        """Return an item by id."""
        return self.items[item_id]

    # ------------------------------------------------------------------ #
    # Main loop / input handling
    # ------------------------------------------------------------------ #

    def run(self) -> None:
        """Print the banner and run the read-eval-print loop until the player quits."""
        self._stream.write(BANNER)
        self.separator()
        self.output(
            "You wake on a cold stone floor with a headache and no memory of how "
            "you arrived. Type 'help' for commands, 'look' to see where you are.",
            record=False,
        )
        self.describe_room(self.current_room(), verbose=True)

        while self._running:
            try:
                raw = input("\n> ")
            except EOFError:
                self._stream.write("\n")
                self.farewell()
                break
            except KeyboardInterrupt:
                self._stream.write("\n")
                self.farewell()
                break
            self.handle_input(raw)

    def farewell(self) -> None:
        """Print the goodbye message and stop the loop."""
        self._running = False
        self.separator()
        self.output(FAREWELL, record=False)
        self.output(
            f"You saw {len(self.state.visited)} room(s) and recorded "
            f"{len(self.state.history)} event(s).",
            record=False,
        )

    def handle_input(self, raw: str) -> None:
        """Normalise, parse and dispatch a single line of player input."""
        text = " ".join(raw.split()).lower()
        if not text:
            return

        tokens = text.split()
        verb, args = tokens[0], " ".join(tokens[1:])

        self.separator()

        command = self._resolve_command(verb)
        if command is not None:
            self._dispatch(command, args)
            return

        direction = self._resolve_direction(verb)
        if direction is not None:
            self.cmd_go(direction)
            return

        self.output(
            f"'{verb}' is not a command I know. Try 'help' for the list.",
            record=False,
        )

    def _dispatch(self, command: str, args: str) -> None:
        """Route a resolved canonical command to its handler."""
        handlers: Dict[str, Callable[[str], None]] = {
            "look": self.cmd_look,
            "examine": self.cmd_examine,
            "go": self.cmd_go,
            "move": self.cmd_go,
            "take": self.cmd_take,
            "drop": self.cmd_drop,
            "inventory": self.cmd_inventory,
            "use": self.cmd_use,
            "help": self.cmd_help,
            "history": self.cmd_history,
            "quit": self.cmd_quit,
        }
        handlers[command](args)

    # ------------------------------------------------------------------ #
    # Parsing helpers
    # ------------------------------------------------------------------ #

    def _resolve_command(self, verb: str) -> Optional[str]:
        """Map a raw verb to a canonical command using aliases and prefixes."""
        verb = verb.strip().lower()
        if verb in self.COMMAND_ALIASES:
            return self.COMMAND_ALIASES[verb]
        if verb in self.CANONICAL_COMMANDS:
            return verb

        matches = [c for c in self.CANONICAL_COMMANDS if c.startswith(verb)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            self.output(
                f"'{verb}' is ambiguous -- did you mean {' or '.join(matches)}?",
                record=False,
            )
        return None

    @staticmethod
    def _resolve_direction(word: str) -> Optional[str]:
        """Map a raw word to a canonical direction, or ``None``."""
        word = word.strip().lower()
        if word in GameEngine.DIRECTION_ALIASES:
            return GameEngine.DIRECTION_ALIASES[word]
        # Allow "n" style single letters that were missed, plus "northwards".
        for canonical, alias in GameEngine.DIRECTION_ALIASES.items():
            if alias.startswith(word) and len(word) >= 1 and canonical.startswith(word):
                return alias
        return None

    def _match_item(
        self, phrase: str, candidates: Sequence[str]
    ) -> Optional[str]:
        """Fuzzy-match a player phrase against a list of candidate item ids.

        Matching order: exact id, exact name, singular/plural name, then a
        unique substring hit in either direction.
        """
        phrase = phrase.strip().lower()
        phrase = phrase[:-1] if phrase.endswith("s") and len(phrase) > 3 else phrase
        if not phrase:
            return None

        for item_id in candidates:
            if item_id == phrase:
                return item_id
        for item_id in candidates:
            if self.items[item_id].name.lower() == phrase:
                return item_id
        for item_id in candidates:
            name = self.items[item_id].name.lower()
            if name == phrase + "s" or name.startswith(phrase + " "):
                return item_id

        hits = [
            item_id
            for item_id in candidates
            if phrase in self.items[item_id].name.lower()
            or item_id.replace("_", " ") in phrase
        ]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            names = ", ".join(self.items[h].name for h in hits)
            self.output(f"Which one did you mean: {names}?")
        return None

    # ------------------------------------------------------------------ #
    # Rendering helpers
    # ------------------------------------------------------------------ #

    def describe_room(self, room: Room, *, verbose: bool = False) -> None:
        """Print a room's name, description, visible items and exits."""
        self.output(f"\n== {room.name} ==")
        self.output(room.describe(self.state), record=verbose)
        if not verbose:
            return

        items = room.visible_items(self.items)
        if items:
            listing = ", ".join(item.name for item in items)
            self.output(f"You can see: {listing}.")
        exits = ", ".join(sorted(room.exits))
        self.output(f"Exits: {exits}.")

    # ------------------------------------------------------------------ #
    # Commands
    # ------------------------------------------------------------------ #

    def cmd_look(self, args: str) -> None:
        """``look`` -- describe the room; ``look at <item>`` -- examine it."""
        args = args.strip()
        if not args:
            self.describe_room(self.current_room(), verbose=True)
            return
        for prefix in ("at ", "around ", "room"):
            if args.startswith(prefix):
                args = args[len(prefix):].strip()
                break
        if not args:
            self.describe_room(self.current_room(), verbose=True)
            return
        self.cmd_examine(args)

    def cmd_examine(self, args: str) -> None:
        """``examine <item>`` -- print an item's description."""
        if not args:
            self.output("Examine what?")
            return
        room = self.current_room()
        candidates = list(room.items) + [
            item_id for item_id in self.state.inventory if item_id not in room.items
        ]
        item_id = self._match_item(args, candidates)
        if item_id is None:
            self.output(f"You see no '{args}' here.")
            return
        self.output(self.items[item_id].describe())

    def cmd_go(self, args: str) -> None:
        """``go <direction>`` -- move through an exit, unlocking if possible."""
        if not args:
            self.output("Go where? Try: north, south, east, west.")
            return
        direction = self._resolve_direction(args.split()[0])
        if direction is None:
            self.output(f"'{args}' is not a direction. Try north, south, east or west.")
            return

        room = self.current_room()
        target_id = room.exits.get(direction)
        if target_id is None:
            self.output(f"There is no way {direction} from the {room.name}.")
            return

        door = room.doors.get(direction)
        if door is not None and door.locked and not self._try_open(door):
            return

        self._move_to(target_id)

    def _try_open(self, door: Door) -> bool:
        """Attempt to unlock ``door``; returns ``True`` if passage is now open."""
        if door.required_flag and self.state.flag(door.required_flag):
            door.locked = False
            self.output(f"The way {door.direction} stands open.")
            return True
        if door.required_item and self.state.has_item(door.required_item):
            key = self.items[door.required_item]
            door.locked = False
            self.output(f"The {key.name} turns in the lock with a satisfying crunch.")
            self.state.record(f"Unlocked the {door.direction} door with the {key.name}.")
            return True
        self.output(door.locked_message)
        self.output(door.requirement_hint())
        return False

    def _move_to(self, room_id: str) -> None:
        """Move the player to ``room_id`` and describe the new room."""
        self.state.current_room_id = room_id
        first_visit = room_id not in self.state.visited
        self.state.visited.add(room_id)
        room = self.current_room()
        self.output(f"You go {self._last_direction or 'onward'}.")
        self.state.record(f"Entered {room.name}.")
        self.describe_room(room, verbose=first_visit)

    # ``_last_direction`` is a tiny convenience set by cmd_go before moving.
    _last_direction: Optional[str] = None

    def cmd_take(self, args: str) -> None:
        """``take <item>`` -- pick an item up from the current room."""
        if not args:
            self.output("Take what?")
            return
        room = self.current_room()
        item_id = self._match_item(args, room.items)
        if item_id is None:
            if self._match_item(args, self.state.inventory) is not None:
                self.output("You are already carrying that.")
            else:
                self.output(f"There is no '{args}' here to take.")
            return

        item = self.items[item_id]
        if not item.portable:
            self.output(f"The {item.name} is part of the room. It stays where it is.")
            return

        room.items.remove(item_id)
        self.state.inventory.append(item_id)
        self.output(f"You take the {item.name}.")
        self.state.record(f"Took the {item.name}.")
        if item.on_take is not None:
            item.on_take(self, self.state)

    def cmd_drop(self, args: str) -> None:
        """``drop <item>`` -- leave a carried item in the current room."""
        if not args:
            self.output("Drop what?")
            return
        item_id = self._match_item(args, self.state.inventory)
        if item_id is None:
            self.output(f"You are not carrying '{args}'.")
            return

        item = self.items[item_id]
        self.state.inventory.remove(item_id)
        self.current_room().items.append(item_id)
        self.output(f"You drop the {item.name}.")
        self.state.record(f"Dropped the {item.name}.")

    def cmd_inventory(self, args: str) -> None:
        """``inventory`` -- list everything the player is carrying."""
        if not self.state.inventory:
            self.output("You are carrying nothing but optimism.")
            return
        names = [self.items[item_id].name for item_id in self.state.inventory]
        self.output("You are carrying:")
        for name in names:
            self.output(f"  - {name}", record=False)

    def cmd_use(self, args: str) -> None:
        """``use <item>`` -- trigger an item's on_use effect."""
        if not args:
            self.output("Use what?")
            return
        item_id = self._match_item(args, self.state.inventory)
        if item_id is None:
            self.output(f"You are not carrying '{args}'.")
            return

        item = self.items[item_id]
        if item.on_use is None:
            self.output(f"Nothing happens. The {item.name} seems purely decorative.")
            return
        self.state.record(f"Used the {item.name}.")
        item.on_use(self, self.state)

    def cmd_help(self, args: str) -> None:
        """``help`` -- print the command reference."""
        self.output(
            "Commands:\n"
            "  look                 describe the current room\n"
            "  look at <item>       examine something (examine / x <item>)\n"
            "  go <direction>       move north/south/east/west (n/s/e/w work too)\n"
            "  take <item>          pick something up (grab <item>)\n"
            "  drop <item>          leave something behind\n"
            "  inventory            list what you carry (i)\n"
            "  use <item>           use an item you are carrying\n"
            "  history              show the last 10 events\n"
            "  help                 show this message\n"
            "  quit                 leave the dungeon (q)\n"
            "\nTip: many commands accept unique prefixes -- 'inv' works for 'inventory'.",
            record=False,
        )

    def cmd_history(self, args: str) -> None:
        """``history`` -- print the last ten recorded events."""
        entries = self.state.recent_history(10)
        if not entries:
            self.output("Nothing has happened yet.")
            return
        self.output("Recent events:")
        for entry in entries:
            self.output(f"  {entry}", record=False)

    def cmd_quit(self, args: str) -> None:
        """``quit`` -- end the game gracefully."""
        self._running = False


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main() -> None:
    """Build the dungeon, create the engine and run the game loop."""
    rooms, items = build_dungeon()
    start_room = "entrance"
    state = GameState(current_room_id=start_room)
    state.visited.add(start_room)

    engine = GameEngine(rooms=rooms, items=items, state=state)

    # Remember the direction of the last move so arrival messages read well.
    original_go = engine.cmd_go

    def go_and_track(args: str) -> None:
        """Wrapper that records the requested direction before moving."""
        engine._last_direction = engine._resolve_direction(args.split()[0]) if args else None
        original_go(args)

    engine.cmd_go = go_and_track  # type: ignore[method-assign]

    engine.run()


if __name__ == "__main__":
    main()
