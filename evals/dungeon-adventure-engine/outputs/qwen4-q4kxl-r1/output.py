```python
#!/usr/bin/env python3
"""The Small Dungeon -- a dependency-free text adventure engine.

The module is organised in four layers, each with a single responsibility:

* **Content model** -- :class:`Item`, :class:`LockedDoor`, :class:`Room` and
  :class:`Dungeon` describe *what the world is*.
* **State** -- :class:`GameState` describes *what is true right now*.
* **Engine** -- :class:`GameEngine` parses player input, mutates the state and
  renders output.  It owns no world data of its own, so the same engine can be
  pointed at any dungeon.
* **World** -- :func:`build_small_dungeon` assembles the demo dungeon.

Run the file directly to play::

    python small_dungeon.py

Only the Python standard library is used.
"""

from __future__ import annotations

import difflib
import re
import sys
import textwrap
from dataclasses import dataclass, field
from typing import (
    Callable,
    Dict,
    FrozenSet,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

__all__ = [
    "Item",
    "LockedDoor",
    "Room",
    "GameState",
    "Dungeon",
    "GameEngine",
    "Command",
    "build_small_dungeon",
    "main",
]

# --------------------------------------------------------------------------- #
# Presentation constants (all immutable -- the engine holds no mutable globals)
# --------------------------------------------------------------------------- #

LINE_WIDTH: int = 66
SEPARATOR: str = "-" * LINE_WIDTH
WIDE_SEPARATOR: str = "=" * LINE_WIDTH
PROMPT: str = "> "
HISTORY_LIMIT: int = 10

BANNER: str = r"""
+------------------------------------------------------------------+
|                                                                  |
|                 T h e   S m a l l   D u n g e o n               |
|                                                                  |
|            A six-room text adventure of keys, levers,            |
|             rust and one extremely smug golden coin.             |
|                                                                  |
+------------------------------------------------------------------+
"""

INTRO: str = (
    "You are a adventurer of modest ambition. Six rooms, five curiosities and "
    "one honest door stand between you and whatever it is you are looking for. "
    "Type 'help' at any time; the dungeon is patient."
)

GOODBYE: str = (
    "You step back out into the daylight, pocket lint and all.\n"
    "Thanks for playing THE SMALL DUNGEON. Goodbye!"
)

# --------------------------------------------------------------------------- #
# Text helpers (pure functions)
# --------------------------------------------------------------------------- #

_TRAILING_PUNCTUATION: str = ".,!;:"

#: Words that carry no meaning when the player names an item.
_STOPWORDS: FrozenSet[str] = frozenset(
    {"the", "a", "an", "some", "my", "our", "your", "that", "this", "of", "at", "to", "up", "it"}
)


def _normalise(text: str) -> str:
    """Lowercase *text*, drop trailing punctuation and collapse whitespace."""
    cleaned = (text or "").strip().lower()
    cleaned = cleaned.rstrip(_TRAILING_PUNCTUATION).strip()
    return re.sub(r"\s+", " ", cleaned)


def _clean_query(text: str) -> str:
    """Normalise *text* and remove filler words such as articles."""
    tokens = [token for token in _normalise(text).split() if token not in _STOPWORDS]
    return " ".join(tokens)


def _singular(word: str) -> str:
    """Return a crude singular form of *word* (``keys`` -> ``key``)."""
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _indefinite_article(noun: str) -> str:
    """Return ``'a'`` or ``'an'`` for *noun*."""
    return "an" if noun[:1].lower() in "aeiou" else "a"


def _wrap(text: str, indent: str = "  ", width: int = LINE_WIDTH) -> str:
    """Word-wrap *text* for terminal display.

    Paragraphs (blocks separated by a blank line) are wrapped individually.
    Blocks that begin with a quotation mark, an apostrophe or whitespace are
    treated as verse or inscriptions and are preserved verbatim.
    """
    if not text:
        return ""
    rendered: List[str] = []
    for block in text.strip().split("\n\n"):
        lines = [line.rstrip() for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        if block.startswith((" ", "\t", "'", '"')):
            rendered.extend(indent + line.strip() for line in lines)
        else:
            rendered.append(
                textwrap.fill(
                    " ".join(line.strip() for line in lines),
                    width=width,
                    initial_indent=indent,
                    subsequent_indent=indent,
                )
            )
    return "\n\n".join(rendered)


def _centered_block(title: str, lines: Sequence[str], width: int = LINE_WIDTH) -> str:
    """Render a centred, boxed block of text used for the victory fanfare."""
    out: List[str] = [WIDE_SEPARATOR, title.center(width)]
    out.extend(line.center(width) for line in lines)
    out.append(WIDE_SEPARATOR)
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# Command vocabulary
# --------------------------------------------------------------------------- #

#: Multi-word (and single-word) phrases that map onto canonical verbs.
#: Longer phrases are tried first, so ``look at key`` is never read as ``look``.
COMMAND_PHRASES: Mapping[str, Tuple[str, ...]] = {
    "examine": ("look at", "examine", "inspect", "x"),
    "take": ("pick up", "grab", "take", "get"),
    "drop": ("put down", "drop"),
    "move": ("go to", "go", "move", "walk", "travel"),
    "look": ("look",),
    "use": ("use", "pull", "read", "activate", "light"),
    "inventory": ("inventory", "inv", "i"),
    "help": ("help", "h", "?"),
    "history": ("history", "hist"),
    "quit": ("quit", "exit", "q"),
    "wait": ("wait", "z"),
}

#: Direction aliases, including the ubiquitous single letters.
DIRECTIONS: Mapping[str, str] = {
    "north": "north", "n": "north", "northwards": "north",
    "south": "south", "s": "south", "southwards": "south",
    "east": "east", "e": "east", "eastwards": "east",
    "west": "west", "w": "west", "westwards": "west",
    "up": "up", "u": "up", "upwards": "up",
    "down": "down", "d": "down", "downwards": "down",
}

#: Human-readable help entries: (how to type it, what it does).
HELP_ENTRIES: Tuple[Tuple[str, str], ...] = (
    ("look, l", "Describe the room you are standing in."),
    ("look at <item>, x <item>", "Examine an item or a feature of the room."),
    ("go <direction>, n/s/e/w", "Move: north, south, east or west."),
    ("take <item>, grab <item>", "Pick something up into your inventory."),
    ("drop <item>", "Leave something you are carrying."),
    ("inventory, inv, i", "List everything you are carrying."),
    ("use <item>, pull <item>, read <item>", "Do something with an item."),
    ("history, hist", "Replay the last few things that happened."),
    ("help, h", "Show this list of commands."),
    ("quit, q", "Leave the dungeon (and the game)."),
)


def _normalise_direction(token: str) -> Optional[str]:
    """Map a raw direction token (``'N'``, ``'northwards'``) onto a canonical one."""
    cleaned = _normalise(token)
    if not cleaned:
        return None
    if cleaned in DIRECTIONS:
        return DIRECTIONS[cleaned]
    for word in cleaned.split():
        if word in DIRECTIONS:
            return DIRECTIONS[word]
    return None


def _match_direction_prefix(token: str) -> Optional[str]:
    """Resolve an unambiguous direction prefix such as ``'nor'`` -> ``north``."""
    if len(token) < 2:
        return None
    matches = {canon for alias, canon in DIRECTIONS.items() if alias.startswith(token)}
    if len(matches) == 1:
        return matches.pop()
    return None


# --------------------------------------------------------------------------- #
# Content model
# --------------------------------------------------------------------------- #


@dataclass
class Item:
    """A tangible object that can be carried, dropped or used.

    Attributes:
        id: Stable identifier used by the rest of the engine.
        name: Display name shown to the player.
        description: Text printed by ``look at <item>``.
        aliases: Extra words the player may use to refer to the item.
        portable: ``False`` for scenery that cannot be picked up.
        on_take: Optional callback run when the player picks the item up.
        on_use: Optional callback run when the player uses the item.

    Both callbacks receive the owning :class:`GameEngine` and may return text
    to be shown to the player (or ``None`` for silence).
    """

    id: str
    name: str
    description: str
    aliases: Tuple[str, ...] = ()
    portable: bool = True
    on_take: Optional[Callable[["GameEngine"], Optional[str]]] = None
    on_use: Optional[Callable[["GameEngine"], Optional[str]]] = None

    def match_score(self, query: str) -> int:
        """Score how well *query* refers to this item.

        ``0`` means "no match"; higher scores are better.  Exact names beat
        substrings, which beat per-token prefix matching, so ``key``, ``keys``
        and ``rusty key`` all find the rusted key.
        """
        cleaned = _clean_query(query)
        if not cleaned:
            return 0
        names = [_normalise(name) for name in (self.id.replace("_", " "), self.name, *self.aliases)]
        singular_names = {_singular(name) for name in names}

        if cleaned in singular_names:
            return 100
        if any(cleaned in name for name in names):
            return 70
        if any(name in cleaned for name in names):
            return 60

        query_tokens = cleaned.split()
        name_tokens = {token for name in names for token in name.split()}
        matched = sum(
            1
            for token in query_tokens
            if any(name_token.startswith(token) or token.startswith(name_token) for name_token in name_tokens)
        )
        if matched == len(query_tokens):
            return 40
        return 10 if matched else 0

    def use(self, engine: "GameEngine") -> Optional[str]:
        """Activate the item, returning any text the engine should display."""
        if self.on_use is None:
            return f"The {_indefinite_article(self.name)} {self.name} does nothing at all."
        return self.on_use(engine)


@dataclass
class LockedDoor:
    """A passage that refuses traffic until a condition is satisfied.

    The door counts as open when either its :attr:`required_flag` is set (some
    other mechanism opened it, e.g. a lever) or its :attr:`unlock_flag` is set
    (the player used :attr:`required_item` on it).
    """

    direction: str
    target: str
    required_item: Optional[str] = None
    required_flag: Optional[str] = None
    unlock_flag: Optional[str] = None
    locked_message: str = "The way is blocked."
    hint: str = ""
    unlock_message: str = "You unlock the door and push it open."

    def is_locked(self, state: "GameState") -> bool:
        """Return ``True`` while the door still refuses passage."""
        if self.required_flag is not None and state.has_flag(self.required_flag):
            return False
        if self.unlock_flag is not None and state.has_flag(self.unlock_flag):
            return False
        return True

    def openable_with(self, state: "GameState") -> bool:
        """Return ``True`` when anything the player carries would open the door."""
        return self.required_item is not None and state.has_item(self.required_item)

    def unlock(self, state: "GameState") -> None:
        """Record in *state* that the door has been opened (the player has not moved)."""
        if self.unlock_flag is not None:
            state.set_flag(self.unlock_flag, True)


@dataclass
class Room:
    """A single location in the dungeon.

    Attributes:
        id: Stable identifier.
        name: Display name.
        description: Static text, or a callable taking the :class:`GameState`
            and returning text (used for rooms whose prose changes).
        exits: Mapping of direction -> destination room id.
        items: Ids of items currently lying in the room.
        locked_doors: Mapping of direction -> :class:`LockedDoor` overriding
            the corresponding exit.
        features: Mapping of keyword -> ``(name, description)`` for scenery the
            player may examine.
    """

    id: str
    name: str
    description: Union[str, Callable[["GameState"], str]]
    exits: Dict[str, str] = field(default_factory=dict)
    items: List[str] = field(default_factory=list)
    locked_doors: Dict[str, LockedDoor] = field(default_factory=dict)
    features: Dict[str, Tuple[str, str]] = field(default_factory=dict)

    def get_description(self, state: "GameState") -> str:
        """Return this room's description, resolved against *state*."""
        if callable(self.description):
            return self.description(state)
        return self.description

    def exit_directions(self) -> List[str]:
        """Return the sorted list of directions that leave this room."""
        return sorted(self.exits)

    def visible_items(self, registry: Mapping[str, "Item"]) -> List[Item]:
        """Return the items lying in this room, in registry order."""
        return [registry[item_id] for item_id in self.items if item_id in registry]

    def add_item(self, item_id: str) -> None:
        """Place *item_id* in this room."""
        if item_id not in self.items:
            self.items.append(item_id)

    def remove_item(self, item_id: str) -> bool:
        """Remove *item_id* from this room; return whether anything was removed."""
        if item_id in self.items:
            self.items.remove(item_id)
            return True
        return False


@dataclass
class Dungeon:
    """An immutable container for a whole world: rooms, items and a start."""

    start_room: str
    rooms: Dict[str, Room]
    items: Dict[str, Item]

    def room(self, room_id: str) -> Room:
        """Look up a room by id."""
        return self.rooms[room_id]

    def item(self, item_id: str) -> Item:
        """Look up an item by id."""
        return self.items[item_id]


# --------------------------------------------------------------------------- #
# State
# --------------------------------------------------------------------------- #


@dataclass
class GameState:
    """Everything that can change while the player plays.

    Attributes:
        current_room: Id of the room the player occupies.
        inventory: Ids of the items the player is carrying.
        visited_rooms: Ids of every room the player has entered.
        flags: Arbitrary boolean state (levers pulled, doors opened, ...).
        history: Every command and in-world event, in order.
    """

    current_room: str
    inventory: List[str] = field(default_factory=list)
    visited_rooms: Set[str] = field(default_factory=set)
    flags: Dict[str, bool] = field(default_factory=dict)
    history: List[str] = field(default_factory=list)

    # -- flags ------------------------------------------------------------- #

    def has_flag(self, name: str) -> bool:
        """Return whether the boolean flag *name* has been set."""
        return bool(self.flags.get(name, False))

    def set_flag(self, name: str, value: bool = True) -> None:
        """Set (or clear) the boolean flag *name*."""
        self.flags[name] = bool(value)

    # -- inventory --------------------------------------------------------- #

    def has_item(self, item_id: str) -> bool:
        """Return whether the player is carrying *item_id*."""
        return item_id in self.inventory

    def add_item(self, item_id: str) -> None:
        """Add *item_id* to the player's inventory."""
        if item_id not in self.inventory:
            self.inventory.append(item_id)

    def remove_item(self, item_id: str) -> bool:
        """Remove *item_id* from the inventory; return whether it was there."""
        if item_id in self.inventory:
            self.inventory.remove(item_id)
            return True
        return False

    # -- history ----------------------------------------------------------- #

    def record(self, message: str) -> None:
        """Append *message* to the event history."""
        if message:
            self.history.append(message)

    def recent(self, count: int = HISTORY_LIMIT) -> List[str]:
        """Return the last *count* history entries, oldest first."""
        return self.history[-count:] if count > 0 else []


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Command:
    """The result of parsing one line of player input.

    Attributes:
        verb: Canonical verb (``"take"``, ``"move"``, ``"noop"``, ``"unknown"``).
        argument: Everything the player typed after the verb.
        raw: The untouched input line, for error messages.
    """

    verb: str
    argument: str
    raw: str


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #


class GameEngine:
    """Parses player input, mutates :class:`GameState` and renders output.

    The engine holds the dungeon (world data) and the state (save data) but no
    world content of its own, and keeps no module-level mutable data.
    """

    def __init__(
        self,
        dungeon: Dungeon,
        state: Optional[GameState] = None,
        *,
        input_fn: Callable[[str], str] = input,
        output_fn: Callable[[str], None] = print,
    ) -> None:
        """Build an engine around *dungeon*.

        Args:
            dungeon: The world to play in.
            state: Existing state to resume, or ``None`` for a fresh game.
            input_fn: Input function, injectable for testing.
            output_fn: Output function, injectable for testing.
        """
        self.dungeon: Dungeon = dungeon
        self.state: GameState = state or GameState(current_room=dungeon.start_room)
        self.state.visited_rooms.add(self.state.current_room)
        self._input: Callable[[str], str] = input_fn
        self._output: Callable[[str], None] = output_fn
        self._quit_requested: bool = False

        # Phrase index, longest phrase first so "look at" wins over "look".
        phrases: List[Tuple[str, str]] = []
        for verb, synonyms in COMMAND_PHRASES.items():
            phrases.extend((synonym, verb) for synonym in synonyms)
        phrases.sort(key=lambda pair: len(pair[0]), reverse=True)
        self._phrase_index: List[Tuple[str, str]] = phrases

        # Exact word -> verb index, used for prefix matching ("inv" -> inventory).
        self._synonym_index: Dict[str, str] = {
            synonym: verb for verb, synonyms in COMMAND_PHRASES.items() for synonym in synonyms
        }

        # Verb -> handler.  Handlers take the argument text and return output.
        self._handlers: Dict[str, Callable[[str], Optional[str]]] = {
            "look": self._cmd_look,
            "examine": self._cmd_examine,
            "take": self._cmd_take,
            "drop": self._cmd_drop,
            "use": self._cmd_use,
            "move": self._cmd_move,
            "inventory": self._cmd_inventory,
            "help": self._cmd_help,
            "history": self._cmd_history,
            "wait": self._cmd_wait,
            "quit": self._cmd_quit,
        }

    # -- public API -------------------------------------------------------- #

    @property
    def current_room(self) -> Room:
        """The room the player currently occupies."""
        return self.dungeon.room(self.state.current_room)

    def parse(self, raw: str) -> Command:
        """Turn a raw input line into a :class:`Command`.

        Handles synonyms (``grab`` = ``take``), partial matches (``inv`` =
        ``inventory``), bare directions (``n`` = ``go north``) and multi-word
        verbs (``look at``).
        """
        text = _normalise(raw)
        if not text:
            return Command("noop", "", raw)

        # 1. Known phrases, longest first.
        for phrase, verb in self._phrase_index:
            if text == phrase:
                return Command(verb, "", raw)
            if text.startswith(phrase + " "):
                return Command(verb, text[len(phrase) + 1:].strip(), raw)

        # 2. A bare direction: "north", "n", "go north".
        direction = _normalise_direction(text)
        if direction is not None:
            return Command("move", direction, raw)

        # 3. A single-word command, exact or unambiguously abbreviated.
        verb = self._match_command(text)
        if verb is not None:
            argument = ""
            return Command(verb, argument, raw)

        # 4. An abbreviated direction: "nor" -> north.
        direction = _match_direction_prefix(text)
        if direction is not None:
            return Command("move", direction, raw)

        return Command("unknown", text, raw)

    def handle_line(self, raw: str) -> bool:
        """Process one line of input.

        Returns ``False`` when the game should end (the player quit), and
        ``True`` otherwise.  Never raises: unexpected errors are reported and
        the loop continues.
        """
        if raw is None:
            return True
        command = self.parse(raw)
        if command.verb == "noop":
            return True

        self.state.record(f"> {raw.strip()}")
        handler = self._handlers.get(command.verb)
        if handler is None:
            self._render(self._unknown_command_text(command.raw))
            return True

        try:
            output = handler(command.argument)
        except Exception as exc:  # pragma: no cover - defensive safety net
            self._render(f"[internal error] {exc.__class__.__name__}: {exc}")
            return True

        if output:
            self._render(output)
        return not self._quit_requested

    def describe_room(self) -> str:
        """Return the full description of the current room, as text."""
        state = self.state
        room = self.current_room
        parts: List[str] = [room.name, "=" * len(room.name), _wrap(room.get_description(state))]

        items = room.visible_items(self.dungeon.items)
        if items:
            listing = ", ".join(f"{_indefinite_article(item.name)} {item.name}" for item in items)
            parts.append(_wrap(f"You can see: {listing}."))

        exits = ", ".join(room.exit_directions())
        parts.append(f"Exits: {exits}" if exits else "There are no visible exits.")
        return "\n\n".join(parts)

    def run(self) -> None:
        """Print the banner and run the read-eval-print loop until the player leaves."""
        self._output(BANNER)
        self._output(_wrap(INTRO))
        self._output(SEPARATOR)
        self._output(self.describe_room())

        while True:
            try:
                raw = self._input(PROMPT)
            except (EOFError, KeyboardInterrupt):
                self._output("")
                self._output(GOODBYE)
                return
            if raw is None:
                self._output(GOODBYE)
                return
            if not self.handle_line(raw):
                self._output(GOODBYE)
                return

    # -- rendering helpers ------------------------------------------------- #

    def _render(self, text: Optional[str]) -> None:
        """Print *text* behind a separator line (descriptive output only)."""
        if not text:
            return
        self._output(SEPARATOR)
        self._output(text)

    def _announce(self, text: str) -> None:
        """Print *text* behind a separator line *and* record it in history."""
        if not text:
            return
        self._render(text)
        self.state.record(text)

    # -- lookup helpers ---------------------------------------------------- #

    def _match_command(self, token: str) -> Optional[str]:
        """Resolve a single token to a canonical verb, allowing abbreviations."""
        if token in self._synonym_index:
            return self._synonym_index[token]
        if len(token) < 2:
            return None
        matches = {verb for synonym, verb in self._synonym_index.items() if synonym.startswith(token)}
        if len(matches) == 1:
            return matches.pop()
        return None

    def _carried_items(self) -> List[Item]:
        """Return the items the player is carrying."""
        return [self.dungeon.item(item_id) for item_id in self.state.inventory]

    def _usable_items(self) -> List[Item]:
        """Return everything the player could act on: carried items plus scenery items."""
        carried_ids = set(self.state.inventory)
        present = [item for item in self.current_room.visible_items(self.dungeon.items) if item.id not in carried_ids]
        return self._carried_items() + present

    def _resolve_item(self, query: str, candidates: Sequence[Item]) -> Tuple[Optional[Item], str]:
        """Find the best-matching item among *candidates*.

        Returns ``(item, "")`` on success or ``(None, error_message)`` on
        failure, distinguishing "not here" from "ambiguous".
        """
        cleaned = _clean_query(query)
        if not cleaned:
            return None, "Which one?"
        scored = [(item.match_score(cleaned), item) for item in candidates]
        scored = [(score, item) for score, item in scored if score > 0]
        if not scored:
            return None, f"You see no {query.strip()!r} here."
        best = max(score for score, _ in scored)
        winners = [item for score, item in scored if score == best]
        if len(winners) > 1:
            names = ", ".join(item.name for item in winners)
            return None, f"{query.strip()!r} is ambiguous -- did you mean: {names}?"
        return winners[0], ""

    def _find_feature(self, query: str) -> Optional[Tuple[str, str]]:
        """Look up examinable scenery in the current room by keyword."""
        cleaned = _clean_query(query)
        if not cleaned:
            return None
        for alias, feature in self.current_room.features.items():
            if alias == cleaned or alias in cleaned or cleaned in alias:
                return feature
        return None

    def _unknown_command_text(self, raw: str) -> str:
        """Build a friendly error for an unrecognised command."""
        tokens = _normalise(raw).split()
        suggestions: List[str] = []
        for token in tokens:
            suggestions.extend(difflib.get_close_matches(token, list(self._synonym_index), n=2, cutoff=0.6))
        unique = list(dict.fromkeys(suggestions))
        message = f"I don't understand {raw.strip()!r}."
        if unique:
            message += f" Did you mean: {', '.join(unique)}?"
        return message + " Type 'help' for the list of things I do understand."

    # -- command handlers -------------------------------------------------- #

    def _cmd_look(self, argument: str) -> str:
        """``look`` -- describe the room, or examine something if given an argument."""
        if argument:
            return self._cmd_examine(argument)
        return self.describe_room()

    def _cmd_examine(self, argument: str) -> str:
        """``look at <x>`` -- describe an item or a piece of scenery."""
        if not argument:
            return "Examine what?"
        feature = self._find_feature(argument)
        if feature is not None:
            name, description = feature
            return f"{name}\n\n{_wrap(description)}"
        item, error = self._resolve_item(argument, self._usable_items())
        if item is None:
            return error
        return f"{item.name}\n\n{_wrap(item.description)}"

    def _cmd_take(self, argument: str) -> str:
        """``take <item>`` -- pick an item up from the current room."""
        if not argument:
            return "Take what?"
        room = self.current_room
        item, error = self._resolve_item(argument, room.visible_items(self.dungeon.items))
        if item is None:
            return error
        if not item.portable:
            return f"The {item.name} is part of the room. It is not coming with you."
        room.remove_item(item.id)
        self.state.add_item(item.id)
        message = f"You pick up {_indefinite_article(item.name)} {item.name}."
        if item.on_take is not None:
            extra = item.on_take(self)
            if extra:
                message = f"{message}\n\n{extra}"
        self._announce(message)
        return ""

    def _cmd_drop(self, argument: str) -> str:
        """``drop <item>`` -- leave a carried item in the current room."""
        if not argument:
            return "Drop what?"
        item, error = self._resolve_item(argument, self._carried_items())
        if item is None:
            return error
        if not self.state.remove_item(item.id):  # pragma: no cover - guarded by lookup
            return f"You are not carrying {_indefinite_article(item.name)} {item.name}."
        self.current_room.add_item(item.id)
        self._announce(f"You drop {_indefinite_article(item.name)} {item.name}.")
        return ""

    def _cmd_use(self, argument: str) -> str:
        """``use <item>`` -- activate an item's effect."""
        if not argument:
            return "Use what?"
        item, error = self._resolve_item(argument, self._usable_items())
        if item is None:
            return error
        return item.use(self)

    def _cmd_inventory(self, argument: str) -> str:
        """``inventory`` -- list what the player is carrying."""
        if not self.state.inventory:
            return "You are carrying nothing but lint and optimism."
        lines = ["You are carrying:"]
        lines.extend(f"  * {item.name}" for item in self._carried_items())
        return "\n".join(lines)

    def _cmd_move(self, argument: str) -> str:
        """``go <direction>`` -- move, handling locked doors along the way."""
        direction = _normalise_direction(argument)
        room = self.current_room
        if direction is None:
            exits = ", ".join(room.exit_directions()) or "none"
            return f"Go where? Available exits: {exits}."
        if direction not in room.exits:
            return f"You can't go {direction} from here."

        door = room.locked_doors.get(direction)
        if door is not None and door.is_locked(self.state):
            if door.openable_with(self.state):
                door.unlock(self.state)
                key = self.dungeon.item(door.required_item or "")
                self.state.record(f"You unlock the way {direction} with the {key.name}.")
                return f"{door.unlock_message}\n\n{self._travel(direction)}"
            blocked = door.locked_message
            if door.hint:
                blocked = f"{blocked}\n\n{door.hint}"
            return blocked

        return self._travel(direction)

    def _travel(self, direction: str) -> str:
        """Move the player in *direction* and return the arrival text."""
        room = self.current_room
        target = self.dungeon.room(room.exits[direction])
        first_visit = target.id not in self.state.visited_rooms
        self.state.current_room = target.id
        self.state.visited_rooms.add(target.id)
        self.state.record(f"You go {direction}, to the {target.name}.")

        text = f"You go {direction}.\n\n{self.describe_room()}"
        if first_visit:
            text += f"\n\n  (New place discovered: {target.name}.)"
        return text

    def _cmd_help(self, argument: str) -> str:
        """``help`` -- list every command the engine understands."""
        lines = ["COMMANDS", "--------"]
        width = max(len(usage) for usage, _ in HELP_ENTRIES) + 4
        for usage, description in HELP_ENTRIES:
            lines.append(f"  {usage.ljust(width)}{_wrap(description, indent='', width=LINE_WIDTH - width)}")
        lines.append("")
        lines.append("  Abbreviations work: 'inv' is 'inventory', 'n' is 'north',")
        lines.append("  'grab' is 'take' and 'examine' is 'look at'.")
        return "\n".join(lines)

    def _cmd_history(self, argument: str) -> str:
        """``history`` -- replay the last few events."""
        entries = self.state.recent(HISTORY_LIMIT)
        if not entries:
            return "Nothing has happened yet. Bold, but nothing."
        start = len(self.state.history) - len(entries) + 1
        lines = [f"Last {len(entries)} event(s):"]
        lines.extend(f"  {number:3d}. {entry}" for number, entry in enumerate(entries, start=start))
        return "\n".join(lines)

    def _cmd_wait(self, argument: str) -> str:
        """``wait`` -- do nothing, dramatically."""
        return "Time passes. Nothing much happens, which is rather the point of a dungeon."

    def _cmd_quit(self, argument: str) -> None:
        """``quit`` -- ask the engine to shut down."""
        self._quit_requested = True
        return None


# --------------------------------------------------------------------------- #
# Item behaviour callbacks
# --------------------------------------------------------------------------- #


def _take_torch(engine: GameEngine) -> Optional[str]:
    """Light the torch and brighten the armory forever after."""
    engine.state.set_flag("armory_lit", True)
    engine.state.record("Your torch catches fire.")
    return (
        "The wick catches with a cheerful whumph and settles into a steady orange "
        "flame. The armory will not look quite so grim now."
    )


def _use_torch(engine: GameEngine) -> Optional[str]:
    """Flavour for waving the torch about."""
    return "You wave the torch. A moth you did not know was there immediately regrets it."


def _use_rusted_key(engine: GameEngine) -> Optional[str]:
    """Explain, helpfully, that the key is for a lock."""
    return (
        "The key is meant for a lock, not for waving about. Somewhere in this "
        "dungeon there is a door that agrees with it."
    )


def _use_coin(engine: GameEngine) -> Optional[str]:
    """The coin's one trick: being insufferable."""
    return (
        "You rub the coin, blow on it, and consider tossing it into a fountain "
        "that is not there. Nothing happens, which is exactly what the coin wants. "
        "It is smug about it."
    )


def _use_lever(engine: GameEngine) -> Optional[str]:
    """Pull the library lever: the bookshelf moves, the west passage opens."""
    state = engine.state
    if state.current_room != "library":
        return "The lever is bolted to the library wall. It is not going anywhere with you."
    if state.has_flag("library_shelf_moved"):
        return "The bookshelf is already hauled aside; the passage stands open."

    state.set_flag("library_shelf_moved", True)
    state.record("You pull the brass lever. The bookshelf grinds aside, baring a passage west.")
    return (
        "You heave the lever down. Somewhere behind the wall a counterweight lets "
        "go, and the great bookshelf grinds half a metre across the flagstones "
        "with a noise like a library clearing its throat.\n\n"
        "A narrow passage gapes in the west wall, cold and smelling of earth."
    )


def _use_scroll(engine: GameEngine) -> Optional[str]:
    """Read the ancient scroll: the secret ending, and the victory fanfare."""
    state = engine.state
    already_won = state.has_flag("won")
    state.set_flag("won", True)

    ending = (
        "You break the fragile seal and unroll the parchment. The ink is brown "
        "with age, but the hand that wrote it was in a hurry:\n\n"
        "   'If you are reading this, you went where the shelves said not to go.\n"
        "    Good. The dungeon was never a prison; it was a lock. The coin is a\n"
        "    joke, the key is a formality, and the lever is the only honest door.\n"
        "    You found the honest door. Take a bow.'\n\n"
        "Candles you did not light gutter into flame, one by one, all the way down "
        "the passage. Somewhere far above, a stone roof remembers how to open."
    )

    if already_won:
        return ending
    state.record("You read the ancient scroll. The secret of the dungeon is revealed.")
    victory = _centered_block(
        "* * *   V I C T O R Y   * * *",
        [
            "You have uncovered the secret of the Small Dungeon.",
            "",
            "Wander a little longer if you like -- the garden is peaceful --",
            "or type 'quit' to slip back out into the world.",
        ],
    )
    return f"{ending}\n\n{victory}"


# --------------------------------------------------------------------------- #
# Dynamic room descriptions
# --------------------------------------------------------------------------- #


def _library_description(state: GameState) -> str:
    """Describe the library; the prose changes once the lever has been pulled."""
    text = (
        "Shelves curve along every wall, sagging under mouldering tomes that "
        "nobody has opened since the last dynasty. Dust muffles your footsteps. "
        "A brass lever protrudes from the wall beside a great bookshelf, and "
        "somebody has labelled the plate beneath it in faded capitals: SHELVES."
    )
    if state.has_flag("library_shelf_moved"):
        text += (
            "\n\nThe bookshelf has been hauled half a metre aside, baring a narrow "
            "passage that runs west into cool, earthy darkness."
        )
    else:
        text += (
            "\n\nThe bookshelf looks far too heavy to shift. The lever, however, "
            "looks far too obvious to leave alone."
        )
    return text


def _armory_description(state: GameState) -> str:
    """Describe the armory; the prose brightens once the torch is lit."""
    text = (
        "Broken weapon racks and dented breastplates line the walls. Most of the "
        "steel surrendered to rust centuries ago. To the north stands a heavy oak "
        "door banded with iron; its keyhole is small, old and very much locked."
    )
    if state.has_flag("armory_lit"):
        text += (
            "\n\nYour torch spits and flickers, throwing restless shadows across the "
            "empty armour. Everything in here looks twice as large and twice as lonely."
        )
    return text


# --------------------------------------------------------------------------- #
# World construction
# --------------------------------------------------------------------------- #


def build_small_dungeon() -> Dungeon:
    """Build and return *The Small Dungeon*: six rooms, five items, one secret."""
    items: Dict[str, Item] = {
        "rusted_key": Item(
            id="rusted_key",
            name="rusted key",
            description=(
                "An iron key pitted with rust. Its bow is shaped like a small, "
                "screaming face. It smells of old locks and older mistakes."
            ),
            aliases=("key", "iron key"),
            on_use=_use_rusted_key,
        ),
        "lever": Item(
            id="lever",
            name="brass lever",
            description=(
                "A heavy brass lever set into a wall plate, labelled in faded "
                "lettering: SHELVES. Somebody took this very seriously."
            ),
            aliases=("lever", "handle"),
            portable=False,  # bolted to the library wall
            on_use=_use_lever,
        ),
        "torch": Item(
            id="torch",
            name="torch",
            description=(
                "A pitch-soaked torch with a stub of wick. It lights itself the "
                "moment you pick it up -- the dungeon is that kind of place."
            ),
            aliases=("torch", "light"),
            on_take=_take_torch,
            on_use=_use_torch,
        ),
        "golden_coin": Item(
            id="golden_coin",
            name="golden coin",
            description=(
                "A golden coin the size of your palm, warm and impossibly clean, "
                "engraved with the profile of a king nobody remembers. It looks at "
                "you the way a cat looks at a door you have not opened yet."
            ),
            aliases=("coin", "gold"),
            on_use=_use_coin,
        ),
        "ancient_scroll": Item(
            id="ancient_scroll",
            name="ancient scroll",
            description=(
                "An ancient scroll, its wax seal long crumbled to dust. The "
                "parchment is covered in a cramped, hurried hand. Try reading it."
            ),
            aliases=("scroll", "parchment"),
            on_use=_use_scroll,
        ),
    }

    rooms: Dict[str, Room] = {
        "entrance": Room(
            id="entrance",
            name="Entrance Hall",
            description=(
                "Cracked flagstones stretch away into the dark. Water drips "
                "somewhere to the north, keeping time like a patient clock. The "
                "heavy front door you came in through has slammed shut behind you; "
                "its hinges will not move again.\n\n"
                "Pale light leaks in from the garden to the south."
            ),
            exits={"north": "library", "east": "armory", "south": "garden"},
            items=["rusted_key"],
            features={
                "door": (
                    "Front door",
                    "Oak, iron-banded, and firmly stuck. Whatever closed it did "
                    "not intend for you to use it again.",
                ),
                "floor": (
                    "Flagstones",
                    "Worn smooth by centuries of feet that are now several kinds "
                    "of dust.",
                ),
            },
        ),
        "library": Room(
            id="library",
            name="Library",
            description=_library_description,
            exits={"south": "entrance", "west": "secret"},
            items=["lever"],
            locked_doors={
                "west": LockedDoor(
                    direction="west",
                    target="secret",
                    required_flag="library_shelf_moved",
                    locked_message="The great bookshelf is bolted to the floor. There is no way through to the west.",
                    hint="The brass lever beside it looks as though it might have opinions on the matter.",
                ),
            },
            features={
                "bookshelf": (
                    "Great bookshelf",
                    "Six feet of oak and impatience. It sits a little too "
                    "squarely in its alcove to be merely furniture.",
                ),
                "shelves": (
                    "Shelves",
                    "Mouldering tomes, mostly in languages that have given up. "
                    "One is a cookbook. You