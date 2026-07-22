from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
import json
import secrets
from typing import Any, Literal

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    ExcludedGenre,
    MovieCache,
    MovieMetadata,
    RecommendationSession,
    ShownRecommendation,
    User,
    UserGenrePreference,
    UserMovie,
    UserTasteProfile,
)
from app.recommender_settings import (
    LIKED_MOVIE_MIN_RATING,
    MOVIE_RATING_MAX,
    MOVIE_RATING_MIN,
)


MovieStatus = Literal["planned", "watched", "disliked"]
VALID_MOVIE_STATUSES: frozenset[str] = frozenset({"planned", "watched", "disliked"})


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


async def update_user_identity(
    session: AsyncSession,
    user_id: int,
    username: str | None,
    first_name: str | None,
) -> User:
    user = await session.get(User, user_id)
    if user is None:
        user = User(
            user_id=user_id,
            username=username,
            first_name=first_name,
        )
        session.add(user)
        await session.flush()
    else:
        user.username = username
        user.first_name = first_name
    return user


async def get_all_users(session: AsyncSession) -> list[User]:
    result = await session.execute(
        select(User).order_by(User.created_at.asc(), User.user_id.asc())
    )
    return list(result.scalars().all())


async def has_genre_preferences(session: AsyncSession, user_id: int) -> bool:
    result = await session.execute(
        select(UserGenrePreference.user_id).where(
            UserGenrePreference.user_id == user_id,
        ).limit(1),
    )
    return result.scalar_one_or_none() is not None


async def set_full_survey_completed(
    session: AsyncSession,
    user_id: int,
    completed: bool = True,
) -> None:
    user = await session.get(User, user_id)
    if user is not None:
        user.full_survey_completed = completed


async def should_show_survey_prompt(
    session: AsyncSession,
    user_id: int,
    cooldown_hours: int,
    *,
    now: datetime | None = None,
) -> bool:
    user = await session.get(User, user_id)
    if (
        user is None
        or user.full_survey_completed
        or user.survey_prompt_disabled
    ):
        return False
    if user.last_survey_prompt_at is None:
        return True

    current_time = now or datetime.now(timezone.utc)
    last_prompt_at = user.last_survey_prompt_at
    if last_prompt_at.tzinfo is None:
        last_prompt_at = last_prompt_at.replace(tzinfo=timezone.utc)
    else:
        last_prompt_at = last_prompt_at.astimezone(timezone.utc)
    return current_time - last_prompt_at >= timedelta(hours=cooldown_hours)


async def record_survey_prompt(
    session: AsyncSession,
    user_id: int,
    *,
    prompted_at: datetime | None = None,
) -> None:
    user = await session.get(User, user_id)
    if user is not None:
        user.last_survey_prompt_at = prompted_at or datetime.now(timezone.utc)


async def disable_survey_prompt(
    session: AsyncSession,
    user_id: int,
) -> None:
    user = await session.get(User, user_id)
    if user is not None:
        user.survey_prompt_disabled = True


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
    await invalidate_recommendation_session(session, user_id)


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


async def replace_excluded_genres(
    session: AsyncSession,
    user_id: int,
    genre_ids: Iterable[int],
) -> None:
    await session.execute(
        delete(ExcludedGenre).where(ExcludedGenre.user_id == user_id),
    )
    session.add_all(
        ExcludedGenre(user_id=user_id, genre_id=genre_id)
        for genre_id in set(genre_ids)
    )
    await invalidate_recommendation_session(session, user_id)


async def get_excluded_genre_ids(
    session: AsyncSession,
    user_id: int,
) -> set[int]:
    result = await session.execute(
        select(ExcludedGenre.genre_id).where(ExcludedGenre.user_id == user_id),
    )
    return set(result.scalars().all())


async def set_genre_excluded(
    session: AsyncSession,
    user_id: int,
    genre_id: int,
    excluded: bool,
) -> None:
    key = {"user_id": user_id, "genre_id": genre_id}
    existing = await session.get(ExcludedGenre, key)
    if excluded and existing is None:
        session.add(ExcludedGenre(**key))
    elif not excluded and existing is not None:
        await session.delete(existing)
    await invalidate_recommendation_session(session, user_id)


def validate_status_rating(status: str, rating: int | None) -> None:
    if status not in VALID_MOVIE_STATUSES:
        raise ValueError(f"Unknown movie status: {status}")

    if status == "watched":
        if rating is None:
            raise ValueError("Rating is required for watched movies")
        if (
            type(rating) is not int
            or rating < MOVIE_RATING_MIN
            or rating > MOVIE_RATING_MAX
        ):
            raise ValueError(
                f"Rating must be an integer from {MOVIE_RATING_MIN} "
                f"to {MOVIE_RATING_MAX}"
            )
        return

    if rating is not None:
        raise ValueError("Rating is only allowed for watched movies")


async def set_status(
    session: AsyncSession,
    user_id: int,
    tmdb_id: int,
    status: MovieStatus,
    rating: int | None = None,
) -> UserMovie:
    validate_status_rating(status, rating)
    movie = await session.get(
        UserMovie,
        {"user_id": user_id, "tmdb_id": tmdb_id},
    )
    was_watched = movie is not None and movie.status == "watched"
    if movie is None:
        movie = UserMovie(
            user_id=user_id,
            tmdb_id=tmdb_id,
            status=status,
            rating=rating,
        )
        session.add(movie)
    else:
        if movie.status == "watched" and status == "planned":
            raise ValueError("Cannot move a watched movie back to planned")
        movie.status = status
        movie.rating = rating

    if was_watched or status == "watched":
        await mark_user_taste_profile_dirty(session, user_id)
    return movie


async def remove_user_movie(
    session: AsyncSession,
    user_id: int,
    tmdb_id: int,
    expected_status: MovieStatus | None = None,
) -> None:
    movie = await session.get(
        UserMovie,
        {"user_id": user_id, "tmdb_id": tmdb_id},
    )
    if movie is None:
        return
    if expected_status is not None and movie.status != expected_status:
        return
    was_watched = movie.status == "watched"
    await session.delete(movie)
    if was_watched:
        await mark_user_taste_profile_dirty(session, user_id)


async def get_user_movie(
    session: AsyncSession,
    user_id: int,
    tmdb_id: int,
) -> UserMovie | None:
    return await session.get(
        UserMovie,
        {"user_id": user_id, "tmdb_id": tmdb_id},
    )


async def get_user_movie_ids(
    session: AsyncSession,
    user_id: int,
    status: MovieStatus | None = None,
) -> set[int]:
    query = select(UserMovie.tmdb_id).where(UserMovie.user_id == user_id)
    if status is not None:
        query = query.where(UserMovie.status == status)
    result = await session.execute(query)
    return set(result.scalars().all())


async def get_excluded_tmdb_ids(session: AsyncSession, user_id: int) -> set[int]:
    return await get_user_movie_ids(session, user_id)


async def get_watched_tmdb_ids(session: AsyncSession, user_id: int) -> set[int]:
    return await get_user_movie_ids(session, user_id, status="watched")


async def get_watched_movies(session: AsyncSession, user_id: int) -> list[UserMovie]:
    result = await session.execute(
        select(UserMovie)
        .where(UserMovie.user_id == user_id, UserMovie.status == "watched")
        .order_by(UserMovie.updated_at.desc()),
    )
    return list(result.scalars().all())


async def get_highly_rated_movies(
    session: AsyncSession,
    user_id: int,
    min_rating: int = LIKED_MOVIE_MIN_RATING,
    limit: int | None = None,
) -> list[UserMovie]:
    query = (
        select(UserMovie)
        .where(
            UserMovie.user_id == user_id,
            UserMovie.status == "watched",
            UserMovie.rating >= min_rating,
        )
        .order_by(UserMovie.rating.desc(), UserMovie.added_at.desc())
    )
    if limit is not None:
        query = query.limit(limit)

    result = await session.execute(query)
    return list(result.scalars().all())


async def cache_movie(session: AsyncSession, movie_data: dict) -> MovieCache:
    cached_movie = await session.get(MovieCache, int(movie_data["tmdb_id"]))
    tmdb_rating = movie_data.get("tmdb_rating")
    if tmdb_rating is None:
        tmdb_rating = movie_data.get("vote_average")
    if tmdb_rating is None and "source" in movie_data:
        tmdb_rating = movie_data.get("rating")
    fields = {
        "title": movie_data.get("title") or "Без названия",
        "year": movie_data.get("year"),
        "genres": json.dumps(movie_data.get("genres", []), ensure_ascii=False),
        "keywords": json.dumps(movie_data.get("keywords", []), ensure_ascii=False),
        "overview": movie_data.get("overview") or "",
        "poster_url": movie_data.get("poster_url"),
        "tmdb_rating": (
            float(tmdb_rating)
            if tmdb_rating is not None
            else None
        ),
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


async def get_movie_metadata(
    session: AsyncSession,
    tmdb_id: int,
) -> MovieMetadata | None:
    return await session.get(MovieMetadata, tmdb_id)


async def cache_movie_metadata(
    session: AsyncSession,
    tmdb_id: int,
    directors: Iterable[int],
    top_cast: Iterable[int],
    keywords: Iterable[int],
) -> MovieMetadata:
    metadata = await session.get(MovieMetadata, tmdb_id)
    fields = {
        "directors": json.dumps(_unique_ints(directors)),
        "top_cast": json.dumps(_unique_ints(top_cast)),
        "keywords": json.dumps(_unique_ints(keywords)),
    }
    if metadata is None:
        metadata = MovieMetadata(tmdb_id=tmdb_id, **fields)
        session.add(metadata)
    else:
        for field_name, value in fields.items():
            setattr(metadata, field_name, value)
        metadata.fetched_at = datetime.now(timezone.utc)
    return metadata


async def get_user_taste_profile(
    session: AsyncSession,
    user_id: int,
) -> UserTasteProfile | None:
    return await session.get(UserTasteProfile, user_id)


async def save_user_taste_profile(
    session: AsyncSession,
    user_id: int,
    directors: dict[str, float],
    actors: dict[str, float],
    keywords: dict[str, float],
    mean_rating: float,
) -> UserTasteProfile:
    profile = await session.get(UserTasteProfile, user_id)
    fields = {
        "directors": json.dumps(directors, sort_keys=True),
        "actors": json.dumps(actors, sort_keys=True),
        "keywords": json.dumps(keywords, sort_keys=True),
        "mean_rating": mean_rating,
        "is_dirty": False,
    }
    if profile is None:
        profile = UserTasteProfile(user_id=user_id, **fields)
        session.add(profile)
    else:
        for field_name, value in fields.items():
            setattr(profile, field_name, value)
        profile.updated_at = datetime.now(timezone.utc)
    return profile


async def mark_user_taste_profile_dirty(
    session: AsyncSession,
    user_id: int,
) -> None:
    profile = await session.get(UserTasteProfile, user_id)
    if profile is None:
        session.add(
            UserTasteProfile(
                user_id=user_id,
                directors="{}",
                actors="{}",
                keywords="{}",
                mean_rating=0,
                is_dirty=True,
            )
        )
    else:
        profile.is_dirty = True


async def add_shown_recommendations(
    session: AsyncSession,
    user_id: int,
    tmdb_ids: list[int],
) -> None:
    if not tmdb_ids:
        return
    now = datetime.now(timezone.utc)
    statement = sqlite_insert(ShownRecommendation).values(
        [
            {
                "user_id": user_id,
                "tmdb_id": tmdb_id,
                "last_shown_at": now,
            }
            for tmdb_id in dict.fromkeys(tmdb_ids)
        ]
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=["user_id", "tmdb_id"],
            set_={"last_shown_at": now},
        )
    )


async def mark_recommendation_shown(
    session: AsyncSession,
    user_id: int,
    tmdb_id: int,
) -> None:
    await add_shown_recommendations(session, user_id, [tmdb_id])


async def get_shown_tmdb_ids(
    session: AsyncSession,
    user_id: int,
    within_days: int | None = None,
) -> set[int]:
    query = select(ShownRecommendation.tmdb_id).where(ShownRecommendation.user_id == user_id)
    if within_days is not None:
        since = datetime.now(timezone.utc) - timedelta(days=within_days)
        query = query.where(ShownRecommendation.last_shown_at >= since)
    result = await session.execute(query)
    return set(result.scalars().all())


async def clear_shown_recommendations(session: AsyncSession, user_id: int) -> None:
    await session.execute(
        delete(ShownRecommendation).where(ShownRecommendation.user_id == user_id),
    )


async def clear_shown_recommendation(
    session: AsyncSession,
    user_id: int,
    tmdb_id: int,
) -> None:
    await session.execute(
        delete(ShownRecommendation).where(
            ShownRecommendation.user_id == user_id,
            ShownRecommendation.tmdb_id == tmdb_id,
        ),
    )


async def get_watched_movie_list(session: AsyncSession, user_id: int) -> list[dict[str, Any]]:
    return await _get_movie_list(session, user_id, status="watched")


async def get_planned_movies(session: AsyncSession, user_id: int) -> list[dict[str, Any]]:
    return await _get_movie_list(session, user_id, status="planned")


async def get_disliked_movies(session: AsyncSession, user_id: int) -> list[dict[str, Any]]:
    return await _get_movie_list(session, user_id, status="disliked")


async def _get_movie_list(
    session: AsyncSession,
    user_id: int,
    status: MovieStatus,
) -> list[dict[str, Any]]:
    result = await session.execute(
        select(UserMovie, MovieCache)
        .outerjoin(MovieCache, MovieCache.tmdb_id == UserMovie.tmdb_id)
        .where(UserMovie.user_id == user_id, UserMovie.status == status)
        .order_by(UserMovie.updated_at.desc()),
    )
    return [
        _movie_list_item(
            tmdb_id=user_movie.tmdb_id,
            movie_cache=movie_cache,
            listed_at=user_movie.updated_at,
            user_rating=user_movie.rating,
        )
        for user_movie, movie_cache in result.all()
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
    await invalidate_recommendation_session(session, user_id)


async def get_user_year_filter(session: AsyncSession, user_id: int) -> tuple[int | None, int | None]:
    user = await session.get(User, user_id)
    if user is None:
        return None, None
    return user.year_filter_from, user.year_filter_to


async def create_recommendation_session(
    session: AsyncSession,
    user_id: int,
    pool: list[dict[str, Any]],
    filters_snapshot: dict[str, Any],
) -> RecommendationSession:
    recommendation_session = await session.get(RecommendationSession, user_id)
    fields = {
        "session_token": secrets.token_urlsafe(6),
        "pool": json.dumps(pool, ensure_ascii=False, separators=(",", ":")),
        "cursor": 0,
        "filters_snapshot": json.dumps(
            filters_snapshot,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
        "created_at": datetime.now(timezone.utc),
    }
    if recommendation_session is None:
        recommendation_session = RecommendationSession(user_id=user_id, **fields)
        session.add(recommendation_session)
    else:
        for field_name, value in fields.items():
            setattr(recommendation_session, field_name, value)
    await session.flush()
    return recommendation_session


async def get_recommendation_session(
    session: AsyncSession,
    user_id: int,
) -> RecommendationSession | None:
    return await session.get(RecommendationSession, user_id)


async def invalidate_recommendation_session(
    session: AsyncSession,
    user_id: int,
) -> None:
    await session.execute(
        delete(RecommendationSession).where(
            RecommendationSession.user_id == user_id,
        ),
    )


async def compare_and_set_recommendation_cursor(
    session: AsyncSession,
    user_id: int,
    session_token: str,
    expected_cursor: int,
    new_cursor: int,
) -> bool:
    result = await session.execute(
        update(RecommendationSession)
        .where(
            RecommendationSession.user_id == user_id,
            RecommendationSession.session_token == session_token,
            RecommendationSession.cursor == expected_cursor,
        )
        .values(cursor=new_cursor),
    )
    return result.rowcount == 1


def _movie_list_item(
    tmdb_id: int,
    movie_cache: MovieCache | None,
    listed_at: datetime,
    user_rating: int | None = None,
) -> dict[str, Any]:
    return {
        "tmdb_id": tmdb_id,
        "title": movie_cache.title if movie_cache else f"TMDB #{tmdb_id}",
        "year": movie_cache.year if movie_cache else None,
        "poster_url": movie_cache.poster_url if movie_cache else None,
        "overview": movie_cache.overview if movie_cache else "",
        "genres": movie_cache.genres if movie_cache else "[]",
        "tmdb_rating": movie_cache.tmdb_rating if movie_cache else None,
        "user_rating": user_rating,
        "listed_at": listed_at,
    }


def _unique_ints(values: Iterable[int]) -> list[int]:
    return list(dict.fromkeys(int(value) for value in values))
