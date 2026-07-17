from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    telegram_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    year_filter_from: Mapped[int | None] = mapped_column(Integer, nullable=True)
    year_filter_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    genre_preferences: Mapped[list["UserGenrePreference"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    movies: Mapped[list["UserMovie"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    shown_recommendations: Mapped[list["ShownRecommendation"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )


class UserGenrePreference(Base):
    __tablename__ = "user_genre_preferences"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        primary_key=True,
    )
    genre: Mapped[str] = mapped_column(String(64), primary_key=True)
    score: Mapped[int] = mapped_column(Integer, nullable=False)

    user: Mapped[User] = relationship(back_populates="genre_preferences")


class MovieCache(Base):
    __tablename__ = "movies_cache"

    tmdb_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    genres: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    keywords: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    overview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    poster_url: Mapped[str | None] = mapped_column(String(512), nullable=True)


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
            "AND rating BETWEEN 0 AND 10 AND rating = CAST(rating AS INTEGER)"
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


class ShownRecommendation(Base):
    __tablename__ = "shown_recommendations"
    __table_args__ = (
        Index("ix_shown_recommendations_user_tmdb", "user_id", "tmdb_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    tmdb_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    shown_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    user: Mapped[User] = relationship(back_populates="shown_recommendations")
