import re
from datetime import date, datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
    and_,
    false,
    or_,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def natural_key(name: str) -> list:
    """Sort key that puts "Party Pack 2" before "Party Pack 10"."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name or "")]


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


PALETTE = [
    "#2f7ed8", "#e4572e", "#29a36a", "#a65fd6", "#f2a541",
    "#17a2b8", "#d63384", "#7d8b2b", "#8c564b", "#5f6caf",
]

SCORING_TYPES = {
    "high": "Highest score wins",
    "low": "Lowest score wins",
    "winloss": "Win / loss (no points)",
    "coop": "Co-op (team vs. game)",
}


class Player(Base):
    """A person who plays. Either synced from Authentik (source='sso') or a local guest."""

    __tablename__ = "players"

    id: Mapped[int] = mapped_column(primary_key=True)
    sub: Mapped[str | None] = mapped_column(String(255), unique=True, index=True)
    username: Mapped[str | None] = mapped_column(String(150), index=True)
    display_name: Mapped[str] = mapped_column(String(150))  # what to call them: nickname, else full name
    full_name: Mapped[str | None] = mapped_column(String(150))  # from sign-in or sync, whatever display_name shows
    email: Mapped[str | None] = mapped_column(String(255))
    avatar_url: Mapped[str | None] = mapped_column(Text)
    color: Mapped[str | None] = mapped_column(String(9))
    source: Mapped[str] = mapped_column(String(10), default="local")  # sso | local
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Forced admin: in OIDC_ADMIN_GROUP (or Authentik superuser when that isn't set). Roles: app/permissions.py
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    role_override: Mapped[str | None] = mapped_column(String(10))
    groups: Mapped[str | None] = mapped_column(Text)  # JSON list of Authentik group names (login + sync)
    last_login: Mapped[datetime | None] = mapped_column(DateTime)
    # When the sign-in provider last said this person signed out (back-channel logout), as a Unix time.
    # Sessions that began before it no longer count.
    signed_out_at: Mapped[float | None] = mapped_column(Float)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    @property
    def display_color(self) -> str:
        return self.color or PALETTE[(self.id or 0) % len(PALETTE)]

    @property
    def other_name(self) -> str:
        """Their full name when they are shown by a nickname, else "". Shown to admins and to themselves."""
        full = self.full_name or ""
        return full if full.lower() != self.display_name.lower() else ""

    @property
    def label_full(self) -> str:
        return f"{self.display_name} ({self.other_name})" if self.other_name else self.display_name

    @classmethod
    def matches(cls, q: str):
        """SQL condition: every word of q is in the person's nickname, full name or username, so "Bobby",
        "Robert Bibby" and "Bobby Bibby" all find the same person. The play form does the same in play-form.js."""
        cols = (cls.display_name, cls.full_name, cls.username)
        return and_(true(), *[or_(*[c.icontains(w, autoescape=True) for c in cols]) for w in q.split()])

    @property
    def initials(self) -> str:
        parts = [p for p in self.display_name.split() if p]
        if not parts:
            return "?"
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][0] + parts[-1][0]).upper()


class Game(Base):
    __tablename__ = "games"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    scoring: Mapped[str] = mapped_column(String(10), default="high")
    uses_rounds: Mapped[bool] = mapped_column(Boolean, default=False)
    round_label: Mapped[str | None] = mapped_column(String(40))  # "Round", "Hand", "Era"...
    min_players: Mapped[int | None] = mapped_column(Integer)
    max_players: Mapped[int | None] = mapped_column(Integer)
    bgg_id: Mapped[int | None] = mapped_column(Integer)
    year: Mapped[int | None] = mapped_column(Integer)
    play_time_min: Mapped[int | None] = mapped_column(Integer)  # box play time, used by the picker
    has_cover: Mapped[bool] = mapped_column(Boolean, default=False)  # cover image in DATA_DIR/covers
    owned: Mapped[bool] = mapped_column(Boolean, default=True)  # on our shelf (manual or BGG collection)
    notes: Mapped[str | None] = mapped_column(Text)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # A game can be part of another one, one level deep (a parent has no parent):
    # - in a box (is_box on the parent, e.g. Quiplash 3 in Jackbox Party Pack 7): a mini-game. The box isn't
    #   played itself, and its mini-games follow its shelf + archive status.
    # - of a normal game (e.g. Uno Flip of Uno): a variant. Both are played; each has its own shelf status.
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("games.id", ondelete="SET NULL"), index=True)
    is_box: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Preset round names, one per line (Mexican Train: "Double 12" ... "Double blank"); rounds past the list are numbered.
    round_names: Mapped[str | None] = mapped_column(Text)

    parent: Mapped["Game | None"] = relationship(remote_side=lambda: [Game.id], back_populates="children")
    children: Mapped[list["Game"]] = relationship(back_populates="parent", order_by=lambda: Game.name)
    plays: Mapped[list["Play"]] = relationship(back_populates="game")
    categories: Mapped[list["GameCategory"]] = relationship(
        back_populates="game", cascade="all, delete-orphan", order_by="GameCategory.position"
    )
    expansions: Mapped[list["GameExpansion"]] = relationship(
        back_populates="game", cascade="all, delete-orphan", order_by="GameExpansion.position"
    )

    @property
    def active_expansions(self) -> list["GameExpansion"]:
        return [e for e in self.expansions if not e.archived]

    @property
    def active_categories(self) -> list["GameCategory"]:
        return [c for c in self.categories if not c.archived]

    @property
    def scoring_label(self) -> str:
        return SCORING_TYPES.get(self.scoring, self.scoring)

    @property
    def round_name_list(self) -> list[str]:
        return [n.strip() for n in (self.round_names or "").splitlines() if n.strip()]

    @property
    def in_box(self) -> bool:
        """A mini-game in a box of games (as opposed to a variant of a playable base game)."""
        return self.parent is not None and self.parent.is_box

    @property
    def family_word(self) -> str:
        """What this game's children are called."""
        return "mini-games" if self.is_box else "variants"

    def cascade_to_children(self, *, archived: bool = False) -> None:
        """A box's mini-games follow it onto/off the shelf, and (when the box itself is archived or restored)
        into/out of the archive. A single mini-game can still be archived on its own. Variants are left alone."""
        if not self.is_box:
            return
        for c in self.children:
            c.owned = self.owned
            if archived:
                c.archived = self.archived


class Play(Base):
    """One session of a game."""

    __tablename__ = "plays"

    id: Mapped[int] = mapped_column(primary_key=True)
    game_id: Mapped[int] = mapped_column(ForeignKey("games.id", ondelete="RESTRICT"), index=True)
    played_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    location: Mapped[str | None] = mapped_column(String(200))
    duration_min: Mapped[int | None] = mapped_column(Integer)
    expansions: Mapped[str | None] = mapped_column(String(500))
    notes: Mapped[str | None] = mapped_column(Text)
    coop_won: Mapped[bool | None] = mapped_column(Boolean)
    winners_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    live_night_id: Mapped[int | None] = mapped_column(ForeignKey("live_nights.id", ondelete="SET NULL"), index=True)
    # How this play was scored when it differs from the game: "winloss" = a points game (e.g. Mexican Train) played
    # as "who won each round, most rounds wins". None = the game's own scoring.
    scoring: Mapped[str | None] = mapped_column(String(10))
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("players.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    game: Mapped[Game] = relationship(back_populates="plays")
    created_by: Mapped[Player | None] = relationship()
    live_night: Mapped["LiveNight | None"] = relationship(back_populates="plays")
    played_with: Mapped[list["GameExpansion"]] = relationship(secondary="play_expansions",
                                                              order_by="GameExpansion.position")
    seats: Mapped[list["PlaySeat"]] = relationship(
        back_populates="play", cascade="all, delete-orphan", order_by="PlaySeat.id"
    )
    rounds: Mapped[list["Round"]] = relationship(
        back_populates="play", cascade="all, delete-orphan", order_by="Round.number"
    )
    category_scores: Mapped[list["CategoryScore"]] = relationship(
        back_populates="play", cascade="all, delete-orphan"
    )
    photos: Mapped[list["PlayPhoto"]] = relationship(
        back_populates="play", cascade="all, delete-orphan", order_by="PlayPhoto.id"
    )

    @property
    def winners(self) -> list[Player]:
        return [s.player for s in self.seats if s.is_winner]

    @property
    def ordered_seats(self) -> list["PlaySeat"]:
        return sorted(self.seats, key=lambda s: (not s.is_winner, s.place is None, s.place or 0, s.id or 0))

    @property
    def effective_scoring(self) -> str:
        return self.scoring or self.game.scoring

    @property
    def by_round_wins(self) -> bool:
        """Won by counting round wins (no points), whether the game is win/loss or was played that way."""
        return self.effective_scoring == "winloss" and bool(self.rounds)

    @property
    def scoring_label(self) -> str:
        return "Most rounds won" if self.by_round_wins else SCORING_TYPES.get(self.effective_scoring, self.effective_scoring)

    @property
    def round_wins(self) -> dict[int, int]:
        out: dict[int, int] = {}
        for r in self.rounds:
            for rs in r.scores:
                if rs.won:
                    out[rs.player_id] = out.get(rs.player_id, 0) + 1
        return out


class PlaySeat(Base):
    """A player's result in one play."""

    __tablename__ = "play_seats"
    __table_args__ = (UniqueConstraint("play_id", "player_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    play_id: Mapped[int] = mapped_column(ForeignKey("plays.id", ondelete="CASCADE"), index=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="RESTRICT"), index=True)
    score: Mapped[float | None] = mapped_column(Float)
    score_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    place: Mapped[int | None] = mapped_column(Integer)
    is_winner: Mapped[bool] = mapped_column(Boolean, default=False)
    team: Mapped[str | None] = mapped_column(String(60))

    play: Mapped[Play] = relationship(back_populates="seats")
    player: Mapped[Player] = relationship()


class Round(Base):
    __tablename__ = "rounds"
    __table_args__ = (UniqueConstraint("play_id", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    play_id: Mapped[int] = mapped_column(ForeignKey("plays.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    label: Mapped[str | None] = mapped_column(String(100))

    play: Mapped[Play] = relationship(back_populates="rounds")
    scores: Mapped[list["RoundScore"]] = relationship(
        back_populates="round", cascade="all, delete-orphan"
    )


class RoundScore(Base):
    __tablename__ = "round_scores"
    __table_args__ = (UniqueConstraint("round_id", "player_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    round_id: Mapped[int] = mapped_column(ForeignKey("rounds.id", ondelete="CASCADE"), index=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="RESTRICT"))
    score: Mapped[float | None] = mapped_column(Float)
    won: Mapped[bool] = mapped_column(Boolean, default=False)

    round: Mapped[Round] = relationship(back_populates="scores")
    player: Mapped[Player] = relationship()


# Which expansions a play used (Catan + Seafarers + 5-6 Player Extension).
play_expansions = Table(
    "play_expansions", Base.metadata,
    Column("play_id", ForeignKey("plays.id", ondelete="CASCADE"), primary_key=True),
    Column("expansion_id", ForeignKey("game_expansions.id", ondelete="CASCADE"), primary_key=True),
)


class GameExpansion(Base):
    """An expansion or extension for a game, and whether it's on our shelf."""

    __tablename__ = "game_expansions"
    __table_args__ = (UniqueConstraint("game_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    game_id: Mapped[int] = mapped_column(ForeignKey("games.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(150))
    owned: Mapped[bool] = mapped_column(Boolean, default=False)
    position: Mapped[int] = mapped_column(Integer, default=0)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)  # removed from the list, kept on old plays

    game: Mapped[Game] = relationship(back_populates="expansions")


class Favorite(Base):
    """A player's favorite game (shown first when they log a play, filterable in the games list and picker)."""

    __tablename__ = "favorites"

    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), primary_key=True)
    game_id: Mapped[int] = mapped_column(ForeignKey("games.id", ondelete="CASCADE"), primary_key=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class GameCategory(Base):
    """A line on a game's score sheet (e.g. 7 Wonders: Military, Coins, Science)."""

    __tablename__ = "game_categories"
    __table_args__ = (UniqueConstraint("game_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    game_id: Mapped[int] = mapped_column(ForeignKey("games.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    position: Mapped[int] = mapped_column(Integer, default=0)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)  # kept for history, hidden for new plays

    game: Mapped[Game] = relationship(back_populates="categories")


class CategoryScore(Base):
    __tablename__ = "category_scores"
    __table_args__ = (UniqueConstraint("play_id", "category_id", "player_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    play_id: Mapped[int] = mapped_column(ForeignKey("plays.id", ondelete="CASCADE"), index=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("game_categories.id", ondelete="RESTRICT"), index=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="RESTRICT"))
    score: Mapped[float] = mapped_column(Float)

    play: Mapped[Play] = relationship(back_populates="category_scores")
    category: Mapped[GameCategory] = relationship()


class GameNight(Base):
    """Optional title/notes for an evening. Plays are grouped into nights by date, not by FK."""

    __tablename__ = "game_nights"

    id: Mapped[int] = mapped_column(primary_key=True)
    night_date: Mapped[date] = mapped_column(Date, unique=True)
    title: Mapped[str | None] = mapped_column(String(150))
    notes: Mapped[str | None] = mapped_column(Text)


class PlayPhoto(Base):
    __tablename__ = "play_photos"

    id: Mapped[int] = mapped_column(primary_key=True)
    play_id: Mapped[int] = mapped_column(ForeignKey("plays.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)  # random file stem in DATA_DIR/photos
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    uploaded_by_id: Mapped[int | None] = mapped_column(ForeignKey("players.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    play: Mapped[Play] = relationship(back_populates="photos")


class Poll(Base):
    """A "what should we play?" vote. Approval voting: each voter ticks every game they'd play."""

    __tablename__ = "polls"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(150))
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("players.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)
    winner_game_id: Mapped[int | None] = mapped_column(ForeignKey("games.id", ondelete="SET NULL"))
    live_night_id: Mapped[int | None] = mapped_column(ForeignKey("live_nights.id", ondelete="CASCADE"), index=True)

    created_by: Mapped[Player | None] = relationship()
    winner: Mapped[Game | None] = relationship()
    options: Mapped[list["PollOption"]] = relationship(
        back_populates="poll", cascade="all, delete-orphan", order_by="PollOption.id"
    )

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


class PollOption(Base):
    __tablename__ = "poll_options"
    __table_args__ = (UniqueConstraint("poll_id", "game_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    poll_id: Mapped[int] = mapped_column(ForeignKey("polls.id", ondelete="CASCADE"), index=True)
    game_id: Mapped[int] = mapped_column(ForeignKey("games.id", ondelete="CASCADE"))

    poll: Mapped[Poll] = relationship(back_populates="options")
    game: Mapped[Game] = relationship()
    votes: Mapped[list["PollVote"]] = relationship(back_populates="option", cascade="all, delete-orphan")


class PollVote(Base):
    __tablename__ = "poll_votes"
    __table_args__ = (UniqueConstraint("option_id", "player_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    option_id: Mapped[int] = mapped_column(ForeignKey("poll_options.id", ondelete="CASCADE"), index=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"))

    option: Mapped[PollOption] = relationship(back_populates="votes")
    player: Mapped[Player] = relationship()


class LiveNight(Base):
    """A game night in progress: people join and leave, bring games, vote on what's next, and keep score live.
    Several can run at once (one at Ryan's, one at his parents'). Ends by hand, or by itself when idle / at the
    night cutoff (see app/live.py). Its plays and votes point back to it, so history shows it as its own night."""

    __tablename__ = "live_nights"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(150))
    location: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)
    host_id: Mapped[int | None] = mapped_column(ForeignKey("players.id", ondelete="SET NULL"))
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)       # UTC
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)                   # UTC; None = still going
    ended_reason: Mapped[str | None] = mapped_column(String(20))                  # ended | idle | cutoff
    last_activity_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)  # UTC
    next_game_id: Mapped[int | None] = mapped_column(ForeignKey("games.id", ondelete="SET NULL"))
    # the game being played right now, kept live by the scorekeeper's phone
    current_game_id: Mapped[int | None] = mapped_column(ForeignKey("games.id", ondelete="SET NULL"))
    current_keeper_id: Mapped[int | None] = mapped_column(ForeignKey("players.id", ondelete="SET NULL"))
    current_state: Mapped[str | None] = mapped_column(Text)    # JSON: the score form's state + a summary to show
    current_version: Mapped[int] = mapped_column(Integer, default=0)
    current_started_at: Mapped[datetime | None] = mapped_column(DateTime)  # UTC
    current_updated_at: Mapped[datetime | None] = mapped_column(DateTime)  # UTC

    host: Mapped[Player | None] = relationship(foreign_keys=[host_id])
    next_game: Mapped[Game | None] = relationship(foreign_keys=[next_game_id])
    current_game: Mapped[Game | None] = relationship(foreign_keys=[current_game_id])
    current_keeper: Mapped[Player | None] = relationship(foreign_keys=[current_keeper_id])
    members: Mapped[list["LiveNightMember"]] = relationship(
        back_populates="night", cascade="all, delete-orphan", order_by="LiveNightMember.joined_at")
    pile: Mapped[list["LiveNightGame"]] = relationship(
        back_populates="night", cascade="all, delete-orphan", order_by="LiveNightGame.added_at")
    plays: Mapped[list["Play"]] = relationship(back_populates="live_night", order_by="Play.played_at")

    @property
    def is_open(self) -> bool:
        return self.ended_at is None

    @property
    def here(self) -> list["LiveNightMember"]:
        return [m for m in self.members if m.left_at is None]


class LiveNightMember(Base):
    """Someone at a live night. Leaving sets left_at; coming back clears it."""

    __tablename__ = "live_night_members"
    __table_args__ = (UniqueConstraint("night_id", "player_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    night_id: Mapped[int] = mapped_column(ForeignKey("live_nights.id", ondelete="CASCADE"), index=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), index=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    left_at: Mapped[datetime | None] = mapped_column(DateTime)

    night: Mapped[LiveNight] = relationship(back_populates="members")
    player: Mapped[Player] = relationship()


class LiveNightGame(Base):
    """A game in the night's pile: what people brought or want to play."""

    __tablename__ = "live_night_games"
    __table_args__ = (UniqueConstraint("night_id", "game_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    night_id: Mapped[int] = mapped_column(ForeignKey("live_nights.id", ondelete="CASCADE"), index=True)
    game_id: Mapped[int] = mapped_column(ForeignKey("games.id", ondelete="CASCADE"))
    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("players.id", ondelete="SET NULL"))
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    night: Mapped[LiveNight] = relationship(back_populates="pile")
    game: Mapped[Game] = relationship()
    added_by: Mapped[Player | None] = relationship()


class AppSetting(Base):
    """Small admin-editable settings (e.g. the BGG username for collection sync)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)


class SyncLog(Base):
    __tablename__ = "sync_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    ran_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ok: Mapped[bool] = mapped_column(Boolean)
    created: Mapped[int] = mapped_column(Integer, default=0)
    updated: Mapped[int] = mapped_column(Integer, default=0)
    deactivated: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(Text)
