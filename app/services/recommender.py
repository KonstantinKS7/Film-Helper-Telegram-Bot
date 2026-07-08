import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import GENRE_ID_BY_NAME, get_genre_id, normalize_genre_name
from app.db import crud
from app.services.tmdb_client import TmdbClient


logger = logging.getLogger(__name__)


async def get_recommendations(
    session: AsyncSession,
    user_id: int,
    top_n: int = 5,
    year_from: int | None = None,
    year_to: int | None = None,
) -> list[dict[str, Any]]:
    watched_ids = await crud.get_watched_tmdb_ids(session, user_id)
    planned_ids = await crud.get_planned_tmdb_ids(session, user_id)
    disliked_ids = await crud.get_disliked_tmdb_ids(session, user_id)
    shown_ids = await crud.get_shown_tmdb_ids(session, user_id)
    genre_preferences = normalize_genre_preferences(
        await crud.get_user_genre_preferences(session, user_id)
    )
    liked_movies = await crud.get_highly_rated_movies(session, user_id, min_rating=7)
    tmdb_client = TmdbClient()

    base_excluded_ids = watched_ids | planned_ids | disliked_ids
    logger.debug(
        "Recommendations start user_id=%s years=%s-%s preferences=%s watched=%s planned=%s disliked=%s shown=%s",
        user_id,
        year_from,
        year_to,
        genre_preferences,
        sorted(watched_ids),
        sorted(planned_ids),
        sorted(disliked_ids),
        sorted(shown_ids),
    )

    recommendations = await _build_recommendations(
        tmdb_client=tmdb_client,
        liked_tmdb_ids=[movie.tmdb_id for movie in liked_movies],
        genre_preferences=genre_preferences,
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        top_n=top_n,
        year_from=year_from,
        year_to=year_to,
    )

    if len(recommendations) < top_n and shown_ids:
        recent_shown_ids = await crud.get_shown_tmdb_ids(session, user_id, within_days=30)
        if recent_shown_ids != shown_ids:
            logger.debug(
                "Not enough candidates (%s/%s). Retry with shown_ids within 30 days: all=%s recent=%s",
                len(recommendations),
                top_n,
                len(shown_ids),
                len(recent_shown_ids),
            )
            recommendations = await _build_recommendations(
                tmdb_client=tmdb_client,
                liked_tmdb_ids=[movie.tmdb_id for movie in liked_movies],
                genre_preferences=genre_preferences,
                base_excluded_ids=base_excluded_ids,
                shown_ids=recent_shown_ids,
                top_n=top_n,
                year_from=year_from,
                year_to=year_to,
            )

    logger.debug("Final recommendations user_id=%s: %s", user_id, _candidate_debug(recommendations))
    return recommendations


async def _build_recommendations(
    tmdb_client: TmdbClient,
    liked_tmdb_ids: list[int],
    genre_preferences: dict[str, int],
    base_excluded_ids: set[int],
    shown_ids: set[int],
    top_n: int,
    year_from: int | None,
    year_to: int | None,
) -> list[dict[str, Any]]:
    if len(liked_tmdb_ids) < 5:
        return await _recommend_by_genres(
            tmdb_client=tmdb_client,
            genre_preferences=genre_preferences,
            base_excluded_ids=base_excluded_ids,
            shown_ids=shown_ids,
            top_n=top_n,
            year_from=year_from,
            year_to=year_to,
        )

    return await _recommend_by_similar_movies(
        tmdb_client=tmdb_client,
        liked_tmdb_ids=liked_tmdb_ids,
        genre_preferences=genre_preferences,
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        top_n=top_n,
        year_from=year_from,
        year_to=year_to,
    )


async def _recommend_by_genres(
    tmdb_client: TmdbClient,
    genre_preferences: dict[str, int],
    base_excluded_ids: set[int],
    shown_ids: set[int],
    top_n: int,
    year_from: int | None,
    year_to: int | None,
) -> list[dict[str, Any]]:
    disliked_genre_ids = _disliked_genre_ids(genre_preferences)
    top_genres = _top_genre_names(genre_preferences, limit=3, min_score=3)
    genre_ids = [
        genre_id
        for genre in top_genres
        if (genre_id := get_genre_id(genre)) is not None and genre_id not in disliked_genre_ids
    ]
    if not genre_ids:
        genre_ids = [
            genre_id
            for genre_id in (
                GENRE_ID_BY_NAME["драма"],
                GENRE_ID_BY_NAME["комедия"],
                GENRE_ID_BY_NAME["триллер"],
            )
            if genre_id not in disliked_genre_ids
        ]

    logger.debug(
        "Cold-start discover genre_ids=%s disliked_genre_ids=%s, year filter postponed=%s-%s",
        genre_ids,
        sorted(disliked_genre_ids),
        year_from,
        year_to,
    )
    # Годовой фильтр намеренно не отправляем в TMDB: сначала собираем широкий пул,
    # затем применяем персональные исключения, историю показов и только потом диапазон лет.
    candidates = await tmdb_client.discover_by_genres(genre_ids, pages=5)
    logger.debug("Cold-start raw candidates: %s", _candidate_debug(candidates))

    filtered = _filter_candidates(
        candidates=candidates,
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        disliked_genre_ids=disliked_genre_ids,
        year_from=year_from,
        year_to=year_to,
    )
    logger.debug("Cold-start filtered candidates: %s", _candidate_debug(filtered))
    return filtered[:top_n]


async def _recommend_by_similar_movies(
    tmdb_client: TmdbClient,
    liked_tmdb_ids: list[int],
    genre_preferences: dict[str, int],
    base_excluded_ids: set[int],
    shown_ids: set[int],
    top_n: int,
    year_from: int | None,
    year_to: int | None,
) -> list[dict[str, Any]]:
    disliked_genre_ids = _disliked_genre_ids(genre_preferences)
    candidates_by_id: dict[int, dict[str, Any]] = {}

    for tmdb_id in liked_tmdb_ids:
        # Годы не передаём в TMDB-клиент: порядок фильтрации должен быть user-specific first.
        similar_movies = await tmdb_client.get_similar_movies(tmdb_id)
        logger.debug("Similar raw candidates source=%s: %s", tmdb_id, _candidate_debug(similar_movies))
        for candidate in similar_movies:
            candidate_id = int(candidate["tmdb_id"])
            if candidate_id in candidates_by_id:
                continue
            candidates_by_id[candidate_id] = candidate

    pooled_candidates = list(candidates_by_id.values())
    logger.debug("Similar pooled candidates: %s", _candidate_debug(pooled_candidates))
    candidates = _filter_candidates(
        candidates=pooled_candidates,
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        disliked_genre_ids=disliked_genre_ids,
        year_from=year_from,
        year_to=year_to,
    )
    logger.debug("Similar filtered candidates: %s", _candidate_debug(candidates))

    if not candidates:
        return await _recommend_by_genres(
            tmdb_client=tmdb_client,
            genre_preferences=genre_preferences,
            base_excluded_ids=base_excluded_ids,
            shown_ids=shown_ids,
            top_n=top_n,
            year_from=year_from,
            year_to=year_to,
        )

    favorite_genre_ids = _favorite_genre_ids(genre_preferences)
    max_popularity = max((movie.get("popularity", 0) for movie in candidates), default=1) or 1

    for movie in candidates:
        # После пользовательских исключений, истории показов и фильтра лет считаем только персональный скор.
        movie["score"] = (
            _genre_match_score(movie.get("genre_ids", []), favorite_genre_ids) * 0.3
            + (float(movie.get("popularity") or 0) / max_popularity) * 0.7
        )

    candidates.sort(key=lambda movie: movie.get("score", 0), reverse=True)
    logger.debug("Similar scored candidates: %s", _candidate_debug(candidates))
    return candidates[:top_n]


def normalize_genre_preferences(preferences: dict[str, int]) -> dict[str, int]:
    normalized: dict[str, int] = {}
    for genre, score in preferences.items():
        normalized[normalize_genre_name(genre)] = score
    return normalized


def _filter_candidates(
    candidates: list[dict[str, Any]],
    base_excluded_ids: set[int],
    shown_ids: set[int],
    disliked_genre_ids: set[int],
    year_from: int | None,
    year_to: int | None,
) -> list[dict[str, Any]]:
    filtered = []
    dropped_by_shown = 0
    for movie in candidates:
        tmdb_id = int(movie["tmdb_id"])
        genre_ids = movie.get("genre_ids", [])
        year = movie.get("year")
        if tmdb_id in base_excluded_ids:
            logger.debug("Drop candidate %s: watched/planned/disliked", tmdb_id)
            continue
        if tmdb_id in shown_ids:
            dropped_by_shown += 1
            logger.debug("Drop candidate %s: already shown", tmdb_id)
            continue
        if _has_any_disliked_genre(genre_ids, disliked_genre_ids):
            logger.debug("Drop candidate %s: disliked genre in %s", tmdb_id, genre_ids)
            continue
        if not _year_in_range(year, year_from, year_to):
            logger.debug("Drop candidate %s: year %s outside %s-%s", tmdb_id, year, year_from, year_to)
            continue
        filtered.append(movie)
    logger.debug(
        "Filter summary: raw=%s kept=%s dropped_by_shown=%s",
        len(candidates),
        len(filtered),
        dropped_by_shown,
    )
    return filtered


def _top_genre_names(
    genre_preferences: dict[str, int],
    limit: int,
    min_score: int = 1,
) -> list[str]:
    return [
        genre
        for genre, score in sorted(
            genre_preferences.items(),
            key=lambda item: item[1],
            reverse=True,
        )
        if score >= min_score
    ][:limit]


def _favorite_genre_ids(genre_preferences: dict[str, int]) -> set[int]:
    top_genres = _top_genre_names(genre_preferences, limit=3, min_score=4)
    return {genre_id for genre in top_genres if (genre_id := get_genre_id(genre)) is not None}


def _disliked_genre_ids(genre_preferences: dict[str, int]) -> set[int]:
    return {
        genre_id
        for genre, score in genre_preferences.items()
        if score <= 2 and (genre_id := get_genre_id(genre)) is not None
    }


def _has_any_disliked_genre(
    candidate_genre_ids: list[int],
    disliked_genre_ids: set[int],
) -> bool:
    if not candidate_genre_ids or not disliked_genre_ids:
        return False
    return bool(set(candidate_genre_ids) & disliked_genre_ids)


def _year_in_range(
    year: int | None,
    year_from: int | None,
    year_to: int | None,
) -> bool:
    if year is None:
        return True
    if year_from is not None and year < year_from:
        return False
    if year_to is not None and year > year_to:
        return False
    return True


def _genre_match_score(candidate_genre_ids: list[int], favorite_genre_ids: set[int]) -> float:
    if not favorite_genre_ids:
        return 0
    if not candidate_genre_ids:
        return 0
    matches = set(candidate_genre_ids) & favorite_genre_ids
    return len(matches) / len(favorite_genre_ids)


def _candidate_debug(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "tmdb_id": movie.get("tmdb_id"),
            "title": movie.get("title"),
            "year": movie.get("year"),
            "genres": movie.get("genre_ids"),
            "score": movie.get("score"),
            "popularity": movie.get("popularity"),
        }
        for movie in candidates
    ]
