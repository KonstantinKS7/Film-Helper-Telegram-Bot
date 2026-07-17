from collections.abc import Iterable
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import GENRE_ID_BY_NAME, get_genre_id, normalize_genre_name
from app.db import crud
from app.recommender_settings import (
    BASE_DISCOVER_PAGES,
    DISLIKED_GENRE_MAX_SCORE,
    FAVORITE_GENRE_MIN_SCORE,
    LEGACY_GENRE_MATCH_WEIGHT,
    LEGACY_POPULARITY_WEIGHT,
    LIKED_MOVIE_MIN_RATING,
    MAX_DISCOVER_PAGES,
    MIN_CANDIDATE_POOL,
    RECOMMENDATION_BATCH_SIZE,
    RETRIEVAL_GENRE_LIMIT,
    RETRIEVAL_GENRE_MIN_SCORE,
    SCORE_NORMALIZATION_FLOOR,
    SHOWN_COOLDOWN_DAYS,
    SIMILARITY_MIN_LIKED_MOVIES,
)
from app.services.tmdb_client import TmdbClient


logger = logging.getLogger(__name__)


async def get_recommendations(
    session: AsyncSession,
    user_id: int,
    top_n: int = RECOMMENDATION_BATCH_SIZE,
    year_from: int | None = None,
    year_to: int | None = None,
    tmdb_client: TmdbClient | None = None,
) -> list[dict[str, Any]]:
    base_excluded_ids = await crud.get_excluded_tmdb_ids(session, user_id)
    shown_ids = await crud.get_shown_tmdb_ids(session, user_id)
    genre_preferences = normalize_genre_preferences(
        await crud.get_user_genre_preferences(session, user_id)
    )
    liked_movies = await crud.get_highly_rated_movies(
        session,
        user_id,
        min_rating=LIKED_MOVIE_MIN_RATING,
    )
    client = tmdb_client or TmdbClient()
    liked_tmdb_ids = [movie.tmdb_id for movie in liked_movies]

    logger.debug(
        "Recommendations start user_id=%s years=%s-%s preferences=%s "
        "excluded=%s shown=%s liked=%s",
        user_id,
        year_from,
        year_to,
        genre_preferences,
        sorted(base_excluded_ids),
        sorted(shown_ids),
        liked_tmdb_ids,
    )

    recommendations = await _build_recommendations(
        tmdb_client=client,
        liked_tmdb_ids=liked_tmdb_ids,
        genre_preferences=genre_preferences,
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        top_n=top_n,
        year_from=year_from,
        year_to=year_to,
    )

    if len(recommendations) < top_n and shown_ids:
        recent_shown_ids = await crud.get_shown_tmdb_ids(
            session,
            user_id,
            within_days=SHOWN_COOLDOWN_DAYS,
        )
        if recent_shown_ids != shown_ids:
            logger.info(
                "Recommendation fallback=shown_cooldown user_id=%s "
                "initial=%s target=%s all_shown=%s recent_shown=%s cooldown_days=%s",
                user_id,
                len(recommendations),
                top_n,
                len(shown_ids),
                len(recent_shown_ids),
                SHOWN_COOLDOWN_DAYS,
            )
            recommendations = await _build_recommendations(
                tmdb_client=client,
                liked_tmdb_ids=liked_tmdb_ids,
                genre_preferences=genre_preferences,
                base_excluded_ids=base_excluded_ids,
                shown_ids=recent_shown_ids,
                top_n=top_n,
                year_from=year_from,
                year_to=year_to,
            )

    logger.debug(
        "Final recommendations user_id=%s: %s",
        user_id,
        _candidate_debug(recommendations),
    )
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
    if len(liked_tmdb_ids) < SIMILARITY_MIN_LIKED_MOVIES:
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
    primary_genre_ids, expanded_genre_ids = _retrieval_genre_ids(
        genre_preferences,
        disliked_genre_ids,
    )
    candidates = await _collect_discover_with_fallback(
        tmdb_client=tmdb_client,
        primary_genre_ids=primary_genre_ids,
        expanded_genre_ids=expanded_genre_ids,
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        disliked_genre_ids=disliked_genre_ids,
        year_from=year_from,
        year_to=year_to,
        target_count=MIN_CANDIDATE_POOL,
    )
    candidates.sort(
        key=lambda item: (
            item.get("vote_average", 0),
            item.get("popularity", 0),
        ),
        reverse=True,
    )
    logger.debug("Genre candidates: %s", _candidate_debug(candidates))
    return candidates[:top_n]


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
        similar_movies = await tmdb_client.get_similar_movies(tmdb_id)
        logger.debug(
            "Similarity raw candidates source=%s: %s",
            tmdb_id,
            _candidate_debug(similar_movies),
        )
        for candidate in similar_movies:
            candidate_id = int(candidate["tmdb_id"])
            candidates_by_id.setdefault(candidate_id, candidate)

    candidates = _filter_candidates(
        candidates=list(candidates_by_id.values()),
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        disliked_genre_ids=disliked_genre_ids,
        year_from=year_from,
        year_to=year_to,
        apply_year_filter=True,
    )
    logger.debug("Similarity filtered candidates: %s", _candidate_debug(candidates))

    if len(candidates) < MIN_CANDIDATE_POOL:
        primary_genre_ids, expanded_genre_ids = _retrieval_genre_ids(
            genre_preferences,
            disliked_genre_ids,
        )
        needed = MIN_CANDIDATE_POOL - len(candidates)
        logger.info(
            "Recommendation fallback=discover_top_up similarity_pool=%s needed=%s",
            len(candidates),
            needed,
        )
        discovery_candidates = await _collect_discover_with_fallback(
            tmdb_client=tmdb_client,
            primary_genre_ids=primary_genre_ids,
            expanded_genre_ids=expanded_genre_ids,
            base_excluded_ids=base_excluded_ids,
            shown_ids=shown_ids,
            disliked_genre_ids=disliked_genre_ids,
            year_from=year_from,
            year_to=year_to,
            target_count=needed,
            preexisting_ids={int(movie["tmdb_id"]) for movie in candidates},
        )
        candidates.extend(discovery_candidates)

    favorite_genre_ids = _favorite_genre_ids(genre_preferences)
    max_popularity = max(
        (float(movie.get("popularity") or 0) for movie in candidates),
        default=SCORE_NORMALIZATION_FLOOR,
    ) or SCORE_NORMALIZATION_FLOOR

    for movie in candidates:
        movie["score"] = (
            _genre_match_score(movie.get("genre_ids", []), favorite_genre_ids)
            * LEGACY_GENRE_MATCH_WEIGHT
            + (float(movie.get("popularity") or 0) / max_popularity)
            * LEGACY_POPULARITY_WEIGHT
        )

    candidates.sort(key=lambda movie: movie.get("score", 0), reverse=True)
    logger.debug("Similarity scored candidates: %s", _candidate_debug(candidates))
    return candidates[:top_n]


async def _collect_discover_with_fallback(
    tmdb_client: TmdbClient,
    primary_genre_ids: list[int],
    expanded_genre_ids: list[int],
    base_excluded_ids: set[int],
    shown_ids: set[int],
    disliked_genre_ids: set[int],
    year_from: int | None,
    year_to: int | None,
    target_count: int,
    preexisting_ids: set[int] | None = None,
) -> list[dict[str, Any]]:
    candidates = await _collect_discover_candidates(
        tmdb_client=tmdb_client,
        genre_ids=primary_genre_ids,
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        disliked_genre_ids=disliked_genre_ids,
        year_from=year_from,
        year_to=year_to,
        target_count=target_count,
        preexisting_ids=preexisting_ids,
    )
    if candidates or expanded_genre_ids == primary_genre_ids:
        return candidates

    logger.info(
        "Recommendation fallback=expanded_genres primary=%s expanded=%s",
        primary_genre_ids,
        expanded_genre_ids,
    )
    return await _collect_discover_candidates(
        tmdb_client=tmdb_client,
        genre_ids=expanded_genre_ids,
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        disliked_genre_ids=disliked_genre_ids,
        year_from=year_from,
        year_to=year_to,
        target_count=target_count,
        preexisting_ids=preexisting_ids,
    )


async def _collect_discover_candidates(
    tmdb_client: TmdbClient,
    genre_ids: list[int],
    base_excluded_ids: set[int],
    shown_ids: set[int],
    disliked_genre_ids: set[int],
    year_from: int | None,
    year_to: int | None,
    target_count: int,
    preexisting_ids: set[int] | None = None,
) -> list[dict[str, Any]]:
    if not genre_ids or target_count <= 0:
        return []

    candidates_by_id: dict[int, dict[str, Any]] = {}
    ignored_ids = preexisting_ids or set()

    for page in range(1, MAX_DISCOVER_PAGES + 1):
        if page == BASE_DISCOVER_PAGES + 1:
            logger.info(
                "Recommendation fallback=extra_discover_pages genres=%s "
                "collected=%s target=%s max_pages=%s",
                genre_ids,
                len(candidates_by_id),
                target_count,
                MAX_DISCOVER_PAGES,
            )

        discover_page = await tmdb_client.discover_by_genres(
            genre_ids,
            year_from=year_from,
            year_to=year_to,
            page=page,
        )
        for candidate in discover_page.movies:
            candidate_id = int(candidate["tmdb_id"])
            if candidate_id in ignored_ids or candidate_id in candidates_by_id:
                continue
            if not _candidate_allowed(
                candidate,
                base_excluded_ids=base_excluded_ids,
                shown_ids=shown_ids,
                disliked_genre_ids=disliked_genre_ids,
                year_from=None,
                year_to=None,
                apply_year_filter=False,
            ):
                continue
            candidates_by_id[candidate_id] = candidate

        logger.debug(
            "Discover page=%s/%s genres=%s accepted=%s target=%s years=%s-%s",
            discover_page.page,
            discover_page.total_pages,
            genre_ids,
            len(candidates_by_id),
            target_count,
            year_from,
            year_to,
        )
        if len(candidates_by_id) >= target_count:
            break
        if discover_page.page >= discover_page.total_pages:
            break

    return list(candidates_by_id.values())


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
    apply_year_filter: bool,
) -> list[dict[str, Any]]:
    filtered = [
        movie
        for movie in candidates
        if _candidate_allowed(
            movie,
            base_excluded_ids=base_excluded_ids,
            shown_ids=shown_ids,
            disliked_genre_ids=disliked_genre_ids,
            year_from=year_from,
            year_to=year_to,
            apply_year_filter=apply_year_filter,
        )
    ]
    logger.debug(
        "Filter summary raw=%s kept=%s year_filter=%s",
        len(candidates),
        len(filtered),
        apply_year_filter,
    )
    return filtered


def _candidate_allowed(
    movie: dict[str, Any],
    base_excluded_ids: set[int],
    shown_ids: set[int],
    disliked_genre_ids: set[int],
    year_from: int | None,
    year_to: int | None,
    apply_year_filter: bool,
) -> bool:
    tmdb_id = int(movie["tmdb_id"])
    genre_ids = movie.get("genre_ids", [])
    if tmdb_id in base_excluded_ids:
        return False
    if tmdb_id in shown_ids:
        return False
    if _has_any_disliked_genre(genre_ids, disliked_genre_ids):
        return False
    if apply_year_filter and not _year_in_range(
        movie.get("year"),
        year_from,
        year_to,
    ):
        return False
    return True


def _retrieval_genre_ids(
    genre_preferences: dict[str, int],
    disliked_genre_ids: set[int],
) -> tuple[list[int], list[int]]:
    top_genres = _top_genre_names(
        genre_preferences,
        limit=RETRIEVAL_GENRE_LIMIT,
        min_score=RETRIEVAL_GENRE_MIN_SCORE,
    )
    primary = [
        genre_id
        for genre_id in _unique_genre_ids(
            get_genre_id(genre) for genre in top_genres
        )
        if genre_id not in disliked_genre_ids
    ]
    if not primary:
        primary = [
            genre_id
            for genre_id in (
                GENRE_ID_BY_NAME["драма"],
                GENRE_ID_BY_NAME["комедия"],
                GENRE_ID_BY_NAME["триллер"],
            )
            if genre_id not in disliked_genre_ids
        ]

    expanded = list(primary)
    expanded.extend(
        genre_id
        for genre_id in GENRE_ID_BY_NAME.values()
        if genre_id not in disliked_genre_ids and genre_id not in expanded
    )
    return primary, expanded


def _unique_genre_ids(genre_ids: Iterable[int | None]) -> list[int]:
    unique: list[int] = []
    for genre_id in genre_ids:
        if genre_id is None or genre_id in unique:
            continue
        unique.append(genre_id)
    return unique


def _top_genre_names(
    genre_preferences: dict[str, int],
    limit: int,
    min_score: int,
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
    top_genres = _top_genre_names(
        genre_preferences,
        limit=RETRIEVAL_GENRE_LIMIT,
        min_score=FAVORITE_GENRE_MIN_SCORE,
    )
    return {
        genre_id
        for genre in top_genres
        if (genre_id := get_genre_id(genre)) is not None
    }


def _disliked_genre_ids(genre_preferences: dict[str, int]) -> set[int]:
    return {
        genre_id
        for genre, score in genre_preferences.items()
        if score <= DISLIKED_GENRE_MAX_SCORE
        and (genre_id := get_genre_id(genre)) is not None
    }


def _has_any_disliked_genre(
    candidate_genre_ids: list[int],
    disliked_genre_ids: set[int],
) -> bool:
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


def _genre_match_score(
    candidate_genre_ids: list[int],
    favorite_genre_ids: set[int],
) -> float:
    if not favorite_genre_ids or not candidate_genre_ids:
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
            "vote_average": movie.get("vote_average"),
            "vote_count": movie.get("vote_count"),
        }
        for movie in candidates
    ]
