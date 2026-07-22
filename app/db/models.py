from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.recommender_settings import MOVIE_RATING_MAX, MOVIE_RATING_MIN


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    telegram_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    first_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    year_filter_from: Mapped[int | None] = mapped_column(Integer, nullable=True)
    year_filter_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    full_survey_completed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="0",
    )
    survey_prompt_disabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="0",
    )
    last_survey_prompt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    genre_preferences: Mapped[list["UserGenrePreference"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    excluded_genres: Mapped[list["ExcludedGenre"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    movies: Mapped[list["UserMovie"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    taste_profile: Mapped["UserTasteProfile | None"] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        uselist=False,
    )
    shown_recommendations: Mapped[list["ShownRecommendation"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    recommendation_session: Mapped["RecommendationSession | None"] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        uselist=False,
    )
    activity_logs: Mapped[list["ActivityLog"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )


class ActivityLog(Base):
    __tablename__ = "activity_log"
    __table_args__ = (
        Index("ix_activity_log_user_created", "user_id", "created_at"),
        Index("ix_activity_log_action_created", "action", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict | None] = mapped_column(
        JSON(none_as_null=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    user: Mapped[User] = relationship(back_populates="activity_logs")


class UserGenrePreference(Base):
    __tablename__ = "user_genre_preferences"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        primary_key=True,
    )
    genre: Mapped[str] = mapped_column(String(64), primary_key=True)
    score: Mapped[int] = mapped_column(Integer, nullable=False)

    user: Mapped[User] = relationship(back_populates="genre_preferences")


class ExcludedGenre(Base):
    __tablename__ = "excluded_genres"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        primary_key=True,
    )
    genre_id: Mapped[int] = mapped_column(Integer, primary_key=True)

    user: Mapped[User] = relationship(back_populates="excluded_genres")


class MovieCache(Base):
    __tablename__ = "movies_cache"

    tmdb_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    genres: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    keywords: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    overview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    poster_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    tmdb_rating: Mapped[float | None] = mapped_column(Float, nullable=True)


class MovieMetadata(Base):
    __tablename__ = "movie_metadata"

    tmdb_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    directors: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    top_cast: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    keywords: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class UserMovie(Base):
    __tablename__ = "user_movies"
    __table_args__ = (
        CheckConstraint(
            "status IN ('planned', 'watched', 'disliked')",
            name="ck_user_movies_status",
        ),
        CheckConstraint(
            "("
            "status = 'watched' AND rating IS NOT NULL "
            f"AND rating BETWEEN {MOVIE_RATING_MIN} AND {MOVIE_RATING_MAX} "
            "AND rating = CAST(rating AS INTEGER)"
            ") OR (status IN ('planned', 'disliked') AND rating IS NULL)",
            name="ck_user_movies_rating_for_status",
        ),
        Index("ix_user_movies_user_status", "user_id", "status"),
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        primary_key=True,
    )
    tmdb_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    user: Mapped[User] = relationship(back_populates="movies")


class UserTasteProfile(Base):
    __tablename__ = "user_taste_profiles"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        primary_key=True,
    )
    directors: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    actors: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    keywords: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    mean_rating: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    is_dirty: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    user: Mapped[User] = relationship(back_populates="taste_profile")


class ShownRecommendation(Base):
    __tablename__ = "shown_recommendations"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "tmdb_id",
            name="uq_shown_recommendations_user_tmdb",
        ),
        Index("ix_shown_recommendations_user_tmdb", "user_id", "tmdb_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    tmdb_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    last_shown_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    user: Mapped[User] = relationship(back_populates="shown_recommendations")


class RecommendationSession(Base):
    __tablename__ = "recommendation_sessions"
    __table_args__ = (
        CheckConstraint("cursor >= 0", name="ck_recommendation_sessions_cursor"),
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        primary_key=True,
    )
    session_token: Mapped[str] = mapped_column(String(16), nullable=False, unique=True)
    pool: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    cursor: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    filters_snapshot: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    user: Mapped[User] = relationship(back_populates="recommendation_session")
