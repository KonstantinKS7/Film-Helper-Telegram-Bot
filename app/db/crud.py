from collections.abc import Iterable
from datetime import datetime, timedelta
import json
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    DislikedMovie,
    MovieCache,
    PlannedMovie,
    ShownRecommendation,
    User,
    UserGenrePreference,
    WatchedMovie,
)


async def get_or_create_user(
    session: AsyncSession,
    user_id: int,
    telegram_username: str | None,
) -> User:
    user = await session.get(User, user_id)
    if user is None:
        user = User(user_id=user_id, telegram_username=telegram_username)
        session.add(user)
        await session.flush()
    elif user.telegram_username != telegram_username:
        user.telegram_username = telegram_username
    return user


async def has_genre_preferences(session: AsyncSession, user_id: int) -> bool:
    result = await session.execute(
        select(UserGenrePreference.user_id).where(
            UserGenrePreference.user_id == user_id,
        ).limit(1),
    )
    return result.scalar_one_or_none() is not None


async def replace_genre_preferences(
    session: AsyncSession,
    user_id: int,
    preferences: Iterable[tuple[str, int]],
) -> None:
    await session.execute(
        delete(UserGenrePreference).where(UserGenrePreference.user_id == user_id),
    )
    session.add_all(
        UserGenrePreference(user_id=user_id, genre=genre, score=score)
        for genre, score in preferences
    )


async def get_genre_preferences(
    session: AsyncSession,
    user_id: int,
) -> list[UserGenrePreference]:
    result = await session.execute(
        select(UserGenrePreference)
        .where(UserGenrePreference.user_id == user_id)
        .order_by(UserGenrePreference.score.desc(), UserGenrePreference.genre.asc()),
    )
    return list(result.scalars().all())


async def get_user_genre_preferences(session: AsyncSession, user_id: int) -> dict[str, int]:
    preferences = await get_genre_preferences(session, user_id)
    return {item.genre: item.score for item in preferences}


async def add_watched_movie(
    session: AsyncSession,
    user_id: int,
    tmdb_id: int,
    rating: float,
) -> WatchedMovie:
    result = await session.execute(
        select(WatchedMovie).where(
            WatchedMovie.user_id == user_id,
            WatchedMovie.tmdb_id == tmdb_id,
        ),
    )
    watched_movie = result.scalar_one_or_none()
    if watched_movie is None:
        watched_movie = WatchedMovie(user_id=user_id, tmdb_id=tmdb_id, rating=rating)
        session.add(watched_movie)
    else:
        watched_movie.rating = rating
    return watched_movie


async def get_watched_movies(session: AsyncSession, user_id: int) -> list[WatchedMovie]:
    result = await session.execute(
        select(WatchedMovie)
        .where(WatchedMovie.user_id == user_id)
        .order_by(WatchedMovie.watched_at.desc()),
    )
    return list(result.scalars().all())


async def get_watched_tmdb_ids(session: AsyncSession, user_id: int) -> set[int]:
    result = await session.execute(
        select(WatchedMovie.tmdb_id).where(WatchedMovie.user_id == user_id),
    )
    return set(result.scalars().all())


async def get_highly_rated_movies(
    session: AsyncSession,
    user_id: int,
    min_rating: float = 7,
) -> list[WatchedMovie]:
    result = await session.execute(
        select(WatchedMovie)
        .where(WatchedMovie.user_id == user_id, WatchedMovie.rating >= min_rating)
        .order_by(WatchedMovie.rating.desc(), WatchedMovie.watched_at.desc()),
    )
    return list(result.scalars().all())


async def cache_movie(session: AsyncSession, movie_data: dict) -> MovieCache:
    cached_movie = await session.get(MovieCache, int(movie_data["tmdb_id"]))
    fields = {
        "title": movie_data.get("title") or "Без названия",
        "year": movie_data.get("year"),
        "genres": json.dumps(movie_data.get("genres", []), ensure_ascii=False),
        "keywords": json.dumps(movie_data.get("keywords", []), ensure_ascii=False),
        "overview": movie_data.get("overview") or "",
        "poster_url": movie_data.get("poster_url"),
    }

    if cached_movie is None:
        cached_movie = MovieCache(tmdb_id=int(movie_data["tmdb_id"]), **fields)
        session.add(cached_movie)
    else:
        for field_name, value in fields.items():
            setattr(cached_movie, field_name, value)
    return cached_movie


async def get_cached_movie(session: AsyncSession, tmdb_id: int) -> MovieCache | None:
    return await session.get(MovieCache, tmdb_id)


async def get_cached_movies_by_ids(
    session: AsyncSession,
    tmdb_ids: Iterable[int],
) -> dict[int, MovieCache]:
    ids = list(set(tmdb_ids))
    if not ids:
        return {}

    result = await session.execute(select(MovieCache).where(MovieCache.tmdb_id.in_(ids)))
    movies = result.scalars().all()
    return {movie.tmdb_id: movie for movie in movies}


async def add_planned_movie(
    session: AsyncSession,
    user_id: int,
    tmdb_id: int,
) -> PlannedMovie:
    planned_movie = await session.get(
        PlannedMovie,
        {"user_id": user_id, "tmdb_id": tmdb_id},
    )
    if planned_movie is None:
        planned_movie = PlannedMovie(user_id=user_id, tmdb_id=tmdb_id)
        session.add(planned_movie)
    return planned_movie


async def remove_planned_movie(session: AsyncSession, user_id: int, tmdb_id: int) -> None:
    await session.execute(
        delete(PlannedMovie).where(
            PlannedMovie.user_id == user_id,
            PlannedMovie.tmdb_id == tmdb_id,
        ),
    )


async def get_planned_tmdb_ids(session: AsyncSession, user_id: int) -> set[int]:
    result = await session.execute(
        select(PlannedMovie.tmdb_id).where(PlannedMovie.user_id == user_id),
    )
    return set(result.scalars().all())


async def add_disliked_movie(
    session: AsyncSession,
    user_id: int,
    tmdb_id: int,
) -> DislikedMovie:
    result = await session.execute(
        select(DislikedMovie).where(
            DislikedMovie.user_id == user_id,
            DislikedMovie.tmdb_id == tmdb_id,
        ),
    )
    disliked_movie = result.scalar_one_or_none()
    if disliked_movie is None:
        disliked_movie = DislikedMovie(user_id=user_id, tmdb_id=tmdb_id)
        session.add(disliked_movie)
    return disliked_movie


async def remove_disliked_movie(session: AsyncSession, user_id: int, tmdb_id: int) -> None:
    await session.execute(
        delete(DislikedMovie).where(
            DislikedMovie.user_id == user_id,
            DislikedMovie.tmdb_id == tmdb_id,
        ),
    )


async def get_disliked_tmdb_ids(session: AsyncSession, user_id: int) -> set[int]:
    result = await session.execute(
        select(DislikedMovie.tmdb_id).where(DislikedMovie.user_id == user_id),
    )
    return set(result.scalars().all())


async def add_shown_recommendations(
    session: AsyncSession,
    user_id: int,
    tmdb_ids: list[int],
) -> None:
    if not tmdb_ids:
        return
    session.add_all(
        ShownRecommendation(user_id=user_id, tmdb_id=tmdb_id)
        for tmdb_id in tmdb_ids
    )


async def get_shown_tmdb_ids(
    session: AsyncSession,
    user_id: int,
    within_days: int | None = None,
) -> set[int]:
    query = select(ShownRecommendation.tmdb_id).where(ShownRecommendation.user_id == user_id)
    if within_days is not None:
        since = datetime.utcnow() - timedelta(days=within_days)
        query = query.where(ShownRecommendation.shown_at >= since)
    result = await session.execute(query)
    return set(result.scalars().all())


async def clear_shown_recommendations(session: AsyncSession, user_id: int) -> None:
    await session.execute(
        delete(ShownRecommendation).where(ShownRecommendation.user_id == user_id),
    )


async def get_watched_movie_list(session: AsyncSession, user_id: int) -> list[dict[str, Any]]:
    result = await session.execute(
        select(WatchedMovie, MovieCache)
        .outerjoin(MovieCache, MovieCache.tmdb_id == WatchedMovie.tmdb_id)
        .where(WatchedMovie.user_id == user_id)
        .order_by(WatchedMovie.watched_at.desc()),
    )
    return [
        _movie_list_item(
            tmdb_id=watched_movie.tmdb_id,
            movie_cache=movie_cache,
            listed_at=watched_movie.watched_at,
            rating=watched_movie.rating,
        )
        for watched_movie, movie_cache in result.all()
    ]


async def get_planned_movies(session: AsyncSession, user_id: int) -> list[dict[str, Any]]:
    result = await session.execute(
        select(PlannedMovie, MovieCache)
        .outerjoin(MovieCache, MovieCache.tmdb_id == PlannedMovie.tmdb_id)
        .where(PlannedMovie.user_id == user_id)
        .order_by(PlannedMovie.planned_at.desc()),
    )
    return [
        _movie_list_item(
            tmdb_id=planned_movie.tmdb_id,
            movie_cache=movie_cache,
            listed_at=planned_movie.planned_at,
        )
        for planned_movie, movie_cache in result.all()
    ]


async def get_disliked_movies(session: AsyncSession, user_id: int) -> list[dict[str, Any]]:
    result = await session.execute(
        select(DislikedMovie, MovieCache)
        .outerjoin(MovieCache, MovieCache.tmdb_id == DislikedMovie.tmdb_id)
        .where(DislikedMovie.user_id == user_id)
        .order_by(DislikedMovie.disliked_at.desc()),
    )
    return [
        _movie_list_item(
            tmdb_id=disliked_movie.tmdb_id,
            movie_cache=movie_cache,
            listed_at=disliked_movie.disliked_at,
        )
        for disliked_movie, movie_cache in result.all()
    ]


async def set_user_year_filter(
    session: AsyncSession,
    user_id: int,
    year_from: int | None,
    year_to: int | None,
) -> None:
    user = await session.get(User, user_id)
    if user is None:
        return
    user.year_filter_from = year_from
    user.year_filter_to = year_to


async def get_user_year_filter(session: AsyncSession, user_id: int) -> tuple[int | None, int | None]:
    user = await session.get(User, user_id)
    if user is None:
        return None, None
    return user.year_filter_from, user.year_filter_to


def _movie_list_item(
    tmdb_id: int,
    movie_cache: MovieCache | None,
    listed_at: datetime,
    rating: float | None = None,
) -> dict[str, Any]:
    return {
        "tmdb_id": tmdb_id,
        "title": movie_cache.title if movie_cache else f"TMDB #{tmdb_id}",
        "year": movie_cache.year if movie_cache else None,
        "poster_url": movie_cache.poster_url if movie_cache else None,
        "overview": movie_cache.overview if movie_cache else "",
        "genres": movie_cache.genres if movie_cache else "[]",
        "rating": rating,
        "listed_at": listed_at,
    }
