from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
import json
import logging
import math
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import GENRE_ID_BY_NAME, get_genre_id, normalize_genre_name
from app.db import crud
from app.recommender_settings import (
    ACTOR_AFFINITY_MULTIPLIER,
    BASE_DISCOVER_PAGES,
    BAYESIAN_PRIOR_RATING,
    BAYESIAN_PRIOR_VOTE_COUNT,
    DIRECTOR_AFFINITY_MULTIPLIER,
    GENRE_RATING_NEUTRAL,
    GENRE_RATING_NORMALIZATION_SCALE,
    GENRE_SCORE_WEIGHT,
    KEYWORD_SCORE_WEIGHT,
    LIKED_MOVIE_MIN_RATING,
    MAX_DISCOVER_PAGES,
    MAX_SCORING_CANDIDATES,
    MIN_CANDIDATE_POOL,
    PERSON_SCORE_WEIGHT,
    POPULARITY_SCORE_WEIGHT,
    QUALITY_SCORE_WEIGHT,
    RECOMMENDATION_BATCH_SIZE,
    RETRIEVAL_GENRE_LIMIT,
    RETRIEVAL_GENRE_MIN_SCORE,
    SCORE_NORMALIZATION_FLOOR,
    SHOWN_COOLDOWN_DAYS,
    SIMILARITY_MIN_LIKED_MOVIES,
    TMDB_RATING_MAX,
)
from app.services.tmdb_client import TmdbClient


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MovieSignals:
    directors: tuple[int, ...]
    actors: tuple[int, ...]
    keywords: tuple[int, ...]


@dataclass(frozen=True)
class TasteProfile:
    directors: dict[str, float]
    actors: dict[str, float]
    keywords: dict[str, float]
    mean_rating: float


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
    excluded_genre_ids = await crud.get_excluded_genre_ids(session, user_id)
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
        "excluded_movies=%s excluded_genres=%s shown=%s liked=%s",
        user_id,
        year_from,
        year_to,
        genre_preferences,
        sorted(base_excluded_ids),
        sorted(excluded_genre_ids),
        sorted(shown_ids),
        liked_tmdb_ids,
    )

    candidates = await _build_candidate_pool(
        tmdb_client=client,
        liked_tmdb_ids=liked_tmdb_ids,
        genre_preferences=genre_preferences,
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        excluded_genre_ids=excluded_genre_ids,
        year_from=year_from,
        year_to=year_to,
    )

    if len(candidates) < top_n and shown_ids:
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
                len(candidates),
                top_n,
                len(shown_ids),
                len(recent_shown_ids),
                SHOWN_COOLDOWN_DAYS,
            )
            candidates = await _build_candidate_pool(
                tmdb_client=client,
                liked_tmdb_ids=liked_tmdb_ids,
                genre_preferences=genre_preferences,
                base_excluded_ids=base_excluded_ids,
                shown_ids=recent_shown_ids,
                excluded_genre_ids=excluded_genre_ids,
                year_from=year_from,
                year_to=year_to,
            )

    if not candidates:
        return []

    taste_profile = await _get_or_build_taste_profile(
        session,
        client,
        user_id,
    )
    ranked = await _score_and_rank_candidates(
        session=session,
        tmdb_client=client,
        candidates=candidates,
        genre_preferences=genre_preferences,
        taste_profile=taste_profile,
    )
    recommendations = ranked[:top_n]
    for movie in recommendations:
        logger.debug(
            "Final score tmdb_id=%s total=%.6f components=%s",
            movie.get("tmdb_id"),
            movie.get("score", 0),
            movie.get("score_components"),
        )
    return recommendations


async def _build_candidate_pool(
    tmdb_client: TmdbClient,
    liked_tmdb_ids: list[int],
    genre_preferences: dict[str, int],
    base_excluded_ids: set[int],
    shown_ids: set[int],
    excluded_genre_ids: set[int],
    year_from: int | None,
    year_to: int | None,
) -> list[dict[str, Any]]:
    if len(liked_tmdb_ids) < SIMILARITY_MIN_LIKED_MOVIES:
        return await _candidate_pool_by_genres(
            tmdb_client=tmdb_client,
            genre_preferences=genre_preferences,
            base_excluded_ids=base_excluded_ids,
            shown_ids=shown_ids,
            excluded_genre_ids=excluded_genre_ids,
            year_from=year_from,
            year_to=year_to,
        )

    return await _candidate_pool_by_similar_movies(
        tmdb_client=tmdb_client,
        liked_tmdb_ids=liked_tmdb_ids,
        genre_preferences=genre_preferences,
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        excluded_genre_ids=excluded_genre_ids,
        year_from=year_from,
        year_to=year_to,
    )


async def _candidate_pool_by_genres(
    tmdb_client: TmdbClient,
    genre_preferences: dict[str, int],
    base_excluded_ids: set[int],
    shown_ids: set[int],
    excluded_genre_ids: set[int],
    year_from: int | None,
    year_to: int | None,
) -> list[dict[str, Any]]:
    primary_genre_ids, expanded_genre_ids = _retrieval_genre_ids(
        genre_preferences,
        excluded_genre_ids,
    )
    candidates = await _collect_discover_with_fallback(
        tmdb_client=tmdb_client,
        primary_genre_ids=primary_genre_ids,
        expanded_genre_ids=expanded_genre_ids,
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        excluded_genre_ids=excluded_genre_ids,
        year_from=year_from,
        year_to=year_to,
        target_count=MIN_CANDIDATE_POOL,
    )
    logger.debug("Genre candidate pool: %s", _candidate_debug(candidates))
    return candidates[:MAX_SCORING_CANDIDATES]


async def _candidate_pool_by_similar_movies(
    tmdb_client: TmdbClient,
    liked_tmdb_ids: list[int],
    genre_preferences: dict[str, int],
    base_excluded_ids: set[int],
    shown_ids: set[int],
    excluded_genre_ids: set[int],
    year_from: int | None,
    year_to: int | None,
) -> list[dict[str, Any]]:
    candidates_by_id: dict[int, dict[str, Any]] = {}

    for source_tmdb_id in liked_tmdb_ids:
        similar_movies = await tmdb_client.get_similar_movies(source_tmdb_id)
        logger.debug(
            "Similarity raw candidates source=%s: %s",
            source_tmdb_id,
            _candidate_debug(similar_movies),
        )
        for source_rank, candidate in enumerate(similar_movies, start=1):
            candidate_id = int(candidate["tmdb_id"])
            existing = candidates_by_id.get(candidate_id)
            if existing is None:
                stored_candidate = dict(candidate)
                stored_candidate["_source_hits"] = 1
                stored_candidate["_source_rank"] = source_rank
                candidates_by_id[candidate_id] = stored_candidate
            else:
                existing["_source_hits"] = int(existing["_source_hits"]) + 1
                existing["_source_rank"] = min(
                    int(existing["_source_rank"]),
                    source_rank,
                )

    candidates = _filter_candidates(
        candidates=list(candidates_by_id.values()),
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        excluded_genre_ids=excluded_genre_ids,
        year_from=year_from,
        year_to=year_to,
        apply_year_filter=True,
    )
    candidates.sort(
        key=lambda movie: (
            int(movie.get("_source_hits") or 0),
            -int(movie.get("_source_rank") or 0),
            float(movie.get("popularity") or 0),
        ),
        reverse=True,
    )
    candidates = candidates[:MAX_SCORING_CANDIDATES]
    logger.debug("Similarity filtered candidate pool: %s", _candidate_debug(candidates))

    if len(candidates) < MIN_CANDIDATE_POOL:
        primary_genre_ids, expanded_genre_ids = _retrieval_genre_ids(
            genre_preferences,
            excluded_genre_ids,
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
            excluded_genre_ids=excluded_genre_ids,
            year_from=year_from,
            year_to=year_to,
            target_count=needed,
            preexisting_ids={int(movie["tmdb_id"]) for movie in candidates},
        )
        candidates.extend(discovery_candidates)

    return candidates[:MAX_SCORING_CANDIDATES]


async def _collect_discover_with_fallback(
    tmdb_client: TmdbClient,
    primary_genre_ids: list[int],
    expanded_genre_ids: list[int],
    base_excluded_ids: set[int],
    shown_ids: set[int],
    excluded_genre_ids: set[int],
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
        excluded_genre_ids=excluded_genre_ids,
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
        excluded_genre_ids=excluded_genre_ids,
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
    excluded_genre_ids: set[int],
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
                excluded_genre_ids=excluded_genre_ids,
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


async def _get_or_fetch_movie_signals(
    session: AsyncSession,
    tmdb_client: TmdbClient,
    tmdb_id: int,
) -> MovieSignals:
    cached = await crud.get_movie_metadata(session, tmdb_id)
    if cached is not None:
        return MovieSignals(
            directors=tuple(_parse_id_list(cached.directors)),
            actors=tuple(_parse_id_list(cached.top_cast)),
            keywords=tuple(_parse_id_list(cached.keywords)),
        )

    payload = await tmdb_client.get_movie_metadata(tmdb_id)
    metadata = await crud.cache_movie_metadata(
        session,
        tmdb_id,
        directors=payload.get("directors", []),
        top_cast=payload.get("top_cast", []),
        keywords=payload.get("keywords", []),
    )
    return MovieSignals(
        directors=tuple(_parse_id_list(metadata.directors)),
        actors=tuple(_parse_id_list(metadata.top_cast)),
        keywords=tuple(_parse_id_list(metadata.keywords)),
    )


async def _get_or_build_taste_profile(
    session: AsyncSession,
    tmdb_client: TmdbClient,
    user_id: int,
) -> TasteProfile:
    cached = await crud.get_user_taste_profile(session, user_id)
    if cached is not None and not cached.is_dirty:
        return TasteProfile(
            directors=_parse_weight_map(cached.directors),
            actors=_parse_weight_map(cached.actors),
            keywords=_parse_weight_map(cached.keywords),
            mean_rating=float(cached.mean_rating),
        )

    watched_movies = await crud.get_watched_movies(session, user_id)
    ratings = [
        int(movie.rating)
        for movie in watched_movies
        if movie.rating is not None
    ]
    mean_rating = sum(ratings) / len(ratings) if ratings else 0.0
    director_weights: defaultdict[str, float] = defaultdict(float)
    actor_weights: defaultdict[str, float] = defaultdict(float)
    keyword_weights: defaultdict[str, float] = defaultdict(float)

    for movie in watched_movies:
        if movie.rating is None:
            continue
        signals = await _get_or_fetch_movie_signals(
            session,
            tmdb_client,
            movie.tmdb_id,
        )
        centered_rating = float(movie.rating) - mean_rating
        _accumulate_weights(director_weights, signals.directors, centered_rating)
        _accumulate_weights(actor_weights, signals.actors, centered_rating)
        _accumulate_weights(keyword_weights, signals.keywords, centered_rating)

    profile = TasteProfile(
        directors=dict(director_weights),
        actors=dict(actor_weights),
        keywords=dict(keyword_weights),
        mean_rating=mean_rating,
    )
    await crud.save_user_taste_profile(
        session,
        user_id,
        directors=profile.directors,
        actors=profile.actors,
        keywords=profile.keywords,
        mean_rating=profile.mean_rating,
    )
    logger.debug(
        "Taste profile rebuilt user_id=%s watched=%s mean=%.3f "
        "directors=%s actors=%s keywords=%s",
        user_id,
        len(watched_movies),
        mean_rating,
        len(profile.directors),
        len(profile.actors),
        len(profile.keywords),
    )
    return profile


async def _score_and_rank_candidates(
    session: AsyncSession,
    tmdb_client: TmdbClient,
    candidates: list[dict[str, Any]],
    genre_preferences: dict[str, int],
    taste_profile: TasteProfile,
) -> list[dict[str, Any]]:
    genre_scores_by_id = _genre_scores_by_id(genre_preferences)
    max_popularity = max(
        (float(movie.get("popularity") or 0) for movie in candidates),
        default=SCORE_NORMALIZATION_FLOOR,
    )
    max_popularity = max(max_popularity, SCORE_NORMALIZATION_FLOOR)

    for movie in candidates:
        signals = await _get_or_fetch_movie_signals(
            session,
            tmdb_client,
            int(movie["tmdb_id"]),
        )
        components = _score_components(
            movie=movie,
            signals=signals,
            genre_scores_by_id=genre_scores_by_id,
            taste_profile=taste_profile,
            max_popularity=max_popularity,
        )
        movie["score_components"] = components
        movie["score"] = sum(
            (
                components["genre"] * GENRE_SCORE_WEIGHT,
                components["person"] * PERSON_SCORE_WEIGHT,
                components["keyword"] * KEYWORD_SCORE_WEIGHT,
                components["quality"] * QUALITY_SCORE_WEIGHT,
                components["popularity"] * POPULARITY_SCORE_WEIGHT,
            )
        )

    candidates.sort(key=lambda movie: float(movie.get("score") or 0), reverse=True)
    return candidates


def _score_components(
    movie: dict[str, Any],
    signals: MovieSignals,
    genre_scores_by_id: dict[int, int],
    taste_profile: TasteProfile,
    max_popularity: float,
) -> dict[str, float]:
    genre_score = _genre_score(movie.get("genre_ids", []), genre_scores_by_id)
    director_score = _normalized_affinity(
        signals.directors,
        taste_profile.directors,
    )
    actor_score = _normalized_affinity(
        signals.actors,
        taste_profile.actors,
    )
    person_score = _clamp(
        director_score * DIRECTOR_AFFINITY_MULTIPLIER
        + actor_score * ACTOR_AFFINITY_MULTIPLIER,
    )
    keyword_score = _normalized_affinity(
        signals.keywords,
        taste_profile.keywords,
    )
    quality_score = _quality_score(
        float(movie.get("vote_average") or 0),
        int(movie.get("vote_count") or 0),
    )
    popularity_score = _popularity_score(
        float(movie.get("popularity") or 0),
        max_popularity,
    )
    return {
        "genre": genre_score,
        "person": person_score,
        "keyword": keyword_score,
        "quality": quality_score,
        "popularity": popularity_score,
    }


def normalize_genre_preferences(preferences: dict[str, int]) -> dict[str, int]:
    normalized: dict[str, int] = {}
    for genre, score in preferences.items():
        normalized[normalize_genre_name(genre)] = score
    return normalized


def _filter_candidates(
    candidates: list[dict[str, Any]],
    base_excluded_ids: set[int],
    shown_ids: set[int],
    excluded_genre_ids: set[int],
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
            excluded_genre_ids=excluded_genre_ids,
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
    excluded_genre_ids: set[int],
    year_from: int | None,
    year_to: int | None,
    apply_year_filter: bool,
) -> bool:
    tmdb_id = int(movie["tmdb_id"])
    candidate_genre_ids = set(movie.get("genre_ids", []))
    if tmdb_id in base_excluded_ids:
        return False
    if tmdb_id in shown_ids:
        return False
    if candidate_genre_ids & excluded_genre_ids:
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
    excluded_genre_ids: set[int],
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
        if genre_id not in excluded_genre_ids
    ]
    if not primary:
        primary = [
            genre_id
            for genre_id in (
                GENRE_ID_BY_NAME["драма"],
                GENRE_ID_BY_NAME["комедия"],
                GENRE_ID_BY_NAME["триллер"],
            )
            if genre_id not in excluded_genre_ids
        ]

    expanded = list(primary)
    expanded.extend(
        genre_id
        for genre_id in GENRE_ID_BY_NAME.values()
        if genre_id not in excluded_genre_ids and genre_id not in expanded
    )
    return primary, expanded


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


def _genre_scores_by_id(
    genre_preferences: dict[str, int],
) -> dict[int, int]:
    result: dict[int, int] = {}
    for genre, score in genre_preferences.items():
        genre_id = get_genre_id(genre)
        if genre_id is not None:
            result[genre_id] = score
    return result


def _genre_score(
    candidate_genre_ids: list[int],
    genre_scores_by_id: dict[int, int],
) -> float:
    if not candidate_genre_ids:
        return 0.0
    normalized_scores = [
        (
            genre_scores_by_id.get(genre_id, GENRE_RATING_NEUTRAL)
            - GENRE_RATING_NEUTRAL
        )
        / GENRE_RATING_NORMALIZATION_SCALE
        for genre_id in candidate_genre_ids
    ]
    return _clamp(sum(normalized_scores) / len(normalized_scores))


def _normalized_affinity(
    entity_ids: Iterable[int],
    profile_weights: dict[str, float],
) -> float:
    ids = list(entity_ids)
    if not ids or not profile_weights:
        return 0.0
    max_absolute_weight = max(
        (abs(weight) for weight in profile_weights.values()),
        default=0.0,
    )
    if max_absolute_weight == 0:
        return 0.0
    scores = [
        profile_weights.get(str(entity_id), 0.0) / max_absolute_weight
        for entity_id in ids
    ]
    return _clamp(sum(scores) / len(scores))


def _quality_score(vote_average: float, vote_count: int) -> float:
    safe_vote_count = max(vote_count, 0)
    bayesian_rating = (
        safe_vote_count * vote_average
        + BAYESIAN_PRIOR_VOTE_COUNT * BAYESIAN_PRIOR_RATING
    ) / (safe_vote_count + BAYESIAN_PRIOR_VOTE_COUNT)
    return _clamp(bayesian_rating / TMDB_RATING_MAX, minimum=0.0)


def _popularity_score(popularity: float, max_popularity: float) -> float:
    safe_popularity = max(popularity, 0.0)
    safe_max_popularity = max(max_popularity, SCORE_NORMALIZATION_FLOOR)
    return math.log1p(safe_popularity) / math.log1p(safe_max_popularity)


def _clamp(
    value: float,
    minimum: float = -1.0,
    maximum: float = 1.0,
) -> float:
    return max(minimum, min(value, maximum))


def _accumulate_weights(
    target: defaultdict[str, float],
    entity_ids: Iterable[int],
    weight: float,
) -> None:
    for entity_id in entity_ids:
        target[str(entity_id)] += weight


def _parse_id_list(raw_json: str) -> list[int]:
    try:
        values = json.loads(raw_json)
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(values, list):
        return []
    return [int(value) for value in values]


def _parse_weight_map(raw_json: str) -> dict[str, float]:
    try:
        values = json.loads(raw_json)
    except (TypeError, json.JSONDecodeError):
        return {}
    if not isinstance(values, dict):
        return {}
    return {str(key): float(value) for key, value in values.items()}


def _unique_genre_ids(genre_ids: Iterable[int | None]) -> list[int]:
    unique: list[int] = []
    for genre_id in genre_ids:
        if genre_id is None or genre_id in unique:
            continue
        unique.append(genre_id)
    return unique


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


def _candidate_debug(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "tmdb_id": movie.get("tmdb_id"),
            "title": movie.get("title"),
            "year": movie.get("year"),
            "genres": movie.get("genre_ids"),
            "score": movie.get("score"),
            "score_components": movie.get("score_components"),
            "popularity": movie.get("popularity"),
            "vote_average": movie.get("vote_average"),
            "vote_count": movie.get("vote_count"),
            "source_hits": movie.get("_source_hits"),
        }
        for movie in candidates
    ]
