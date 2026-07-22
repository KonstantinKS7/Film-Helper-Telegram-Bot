import asyncio
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
import json
import logging
import math
import time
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
    MAX_SIMILARITY_SEEDS,
    METADATA_CONCURRENCY_LIMIT,
    MIN_CANDIDATE_POOL,
    PERSON_SCORE_WEIGHT,
    POPULARITY_SCORE_WEIGHT,
    QUALITY_SCORE_WEIGHT,
    RECOMMENDATION_BATCH_SIZE,
    RETRIEVAL_GENRE_LIMIT,
    RETRIEVAL_GENRE_MIN_SCORE,
    SCORE_NORMALIZATION_FLOOR,
    SHOWN_COOLDOWN_DAYS,
    SIMILARITY_CONCURRENCY_LIMIT,
    SIMILARITY_MIN_LIKED_MOVIES,
    SIMILARITY_REQUEST_RETRIES,
    TMDB_RATING_MAX,
    TOP_METADATA_CANDIDATES,
)
from app.services.tmdb_client import TmdbClient, TmdbUnavailableError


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
    manual_genre_id: int | None = None,
    tmdb_client: TmdbClient | None = None,
) -> list[dict[str, Any]]:
    base_excluded_ids = await crud.get_excluded_tmdb_ids(session, user_id)
    shown_ids = await crud.get_shown_tmdb_ids(session, user_id)
    excluded_genre_ids = await crud.get_excluded_genre_ids(session, user_id)
    effective_excluded_genre_ids = excluded_genre_ids - (
        {manual_genre_id} if manual_genre_id is not None else set()
    )
    genre_preferences = normalize_genre_preferences(
        await crud.get_user_genre_preferences(session, user_id)
    )
    liked_movies = await crud.get_highly_rated_movies(
        session,
        user_id,
        min_rating=LIKED_MOVIE_MIN_RATING,
        limit=MAX_SIMILARITY_SEEDS,
    )
    client = tmdb_client or TmdbClient()
    liked_tmdb_ids = [movie.tmdb_id for movie in liked_movies]

    logger.debug(
        "Recommendations start user_id=%s years=%s-%s preferences=%s "
        "excluded_movies=%s excluded_genres=%s shown=%s liked=%s manual_genre=%s",
        user_id,
        year_from,
        year_to,
        genre_preferences,
        sorted(base_excluded_ids),
        sorted(excluded_genre_ids),
        sorted(shown_ids),
        liked_tmdb_ids,
        manual_genre_id,
    )

    candidates = await _build_candidate_pool(
        tmdb_client=client,
        liked_tmdb_ids=liked_tmdb_ids,
        genre_preferences=genre_preferences,
        base_excluded_ids=base_excluded_ids,
        shown_ids=shown_ids,
        excluded_genre_ids=effective_excluded_genre_ids,
        year_from=year_from,
        year_to=year_to,
        manual_genre_id=manual_genre_id,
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
                excluded_genre_ids=effective_excluded_genre_ids,
                year_from=year_from,
                year_to=year_to,
                manual_genre_id=manual_genre_id,
            )

    if not candidates:
        return []

    taste_profile_started_at = time.perf_counter()
    taste_profile = await _get_or_build_taste_profile(
        session,
        client,
        user_id,
    )
    logger.debug(
        "Recommendation timing stage=taste_profile duration_ms=%.2f user_id=%s",
        (time.perf_counter() - taste_profile_started_at) * 1000,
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
    manual_genre_id: int | None = None,
) -> list[dict[str, Any]]:
    if manual_genre_id is not None or len(liked_tmdb_ids) < SIMILARITY_MIN_LIKED_MOVIES:
        return await _candidate_pool_by_genres(
            tmdb_client=tmdb_client,
            genre_preferences=genre_preferences,
            base_excluded_ids=base_excluded_ids,
            shown_ids=shown_ids,
            excluded_genre_ids=excluded_genre_ids,
            year_from=year_from,
            year_to=year_to,
            manual_genre_id=manual_genre_id,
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
    manual_genre_id: int | None = None,
) -> list[dict[str, Any]]:
    if manual_genre_id is None:
        primary_genre_ids, expanded_genre_ids = _retrieval_genre_ids(
            genre_preferences,
            excluded_genre_ids,
        )
    else:
        primary_genre_ids = [manual_genre_id]
        expanded_genre_ids = [manual_genre_id]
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
        required_genre_id=manual_genre_id,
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
    semaphore = asyncio.Semaphore(SIMILARITY_CONCURRENCY_LIMIT)
    seed_started_at = time.perf_counter()
    seed_results = await asyncio.gather(
        *(
            _get_similar_movies_with_retry(
                tmdb_client=tmdb_client,
                source_tmdb_id=source_tmdb_id,
                semaphore=semaphore,
            )
            for source_tmdb_id in liked_tmdb_ids
        ),
        return_exceptions=True,
    )
    logger.debug(
        "Recommendation timing stage=seed_requests duration_ms=%.2f seeds=%s",
        (time.perf_counter() - seed_started_at) * 1000,
        len(liked_tmdb_ids),
    )
    failed_seed_count = 0

    for source_tmdb_id, seed_result in zip(liked_tmdb_ids, seed_results):
        if isinstance(seed_result, asyncio.CancelledError):
            raise seed_result
        if isinstance(seed_result, BaseException):
            failed_seed_count += 1
            logger.warning(
                "Similarity seed failed source=%s after %s attempts: %s",
                source_tmdb_id,
                SIMILARITY_REQUEST_RETRIES + 1,
                seed_result,
            )
            continue

        similar_movies = seed_result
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

    logger.info(
        "Similarity seeds completed total=%s successful=%s failed=%s "
        "raw_candidates=%s",
        len(liked_tmdb_ids),
        len(liked_tmdb_ids) - failed_seed_count,
        failed_seed_count,
        len(candidates_by_id),
    )
    if (
        liked_tmdb_ids
        and failed_seed_count == len(liked_tmdb_ids)
        and not candidates_by_id
    ):
        raise TmdbUnavailableError("All similarity seed requests failed")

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


async def _get_similar_movies_with_retry(
    tmdb_client: TmdbClient,
    source_tmdb_id: int,
    semaphore: asyncio.Semaphore,
) -> list[dict[str, Any]]:
    for attempt in range(1, SIMILARITY_REQUEST_RETRIES + 2):
        try:
            async with semaphore:
                return await tmdb_client.get_similar_movies(source_tmdb_id)
        except TmdbUnavailableError as error:
            if attempt > SIMILARITY_REQUEST_RETRIES:
                raise
            logger.warning(
                "Similarity seed request failed source=%s attempt=%s/%s; "
                "retrying: %s",
                source_tmdb_id,
                attempt,
                SIMILARITY_REQUEST_RETRIES + 1,
                error,
            )

    raise AssertionError("Similarity retry loop finished unexpectedly")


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
    required_genre_id: int | None = None,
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
        required_genre_id=required_genre_id,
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
        required_genre_id=required_genre_id,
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
    required_genre_id: int | None = None,
) -> list[dict[str, Any]]:
    if not genre_ids or target_count <= 0:
        return []

    candidates_by_id: dict[int, dict[str, Any]] = {}
    ignored_ids = preexisting_ids or set()
    discover_started_at = time.perf_counter()
    requested_pages = 0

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
        requested_pages += 1
        for candidate in discover_page.movies:
            candidate_id = int(candidate["tmdb_id"])
            if candidate_id in ignored_ids or candidate_id in candidates_by_id:
                continue
            if (
                required_genre_id is not None
                and required_genre_id not in (candidate.get("genre_ids") or [])
            ):
                continue
            if not _candidate_allowed(
                candidate,
                base_excluded_ids=base_excluded_ids,
                shown_ids=shown_ids,
                excluded_genre_ids=excluded_genre_ids,
                year_from=year_from,
                year_to=year_to,
                apply_year_filter=True,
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

    logger.debug(
        "Recommendation timing stage=discover duration_ms=%.2f genres=%s "
        "pages=%s candidates=%s",
        (time.perf_counter() - discover_started_at) * 1000,
        genre_ids,
        requested_pages,
        len(candidates_by_id),
    )
    return list(candidates_by_id.values())


async def _get_or_fetch_movie_signals(
    session: AsyncSession,
    tmdb_client: TmdbClient,
    tmdb_id: int,
) -> MovieSignals:
    cached = await crud.get_movie_metadata(session, tmdb_id)
    if cached is not None:
        return _movie_signals_from_metadata(cached)

    payload = await tmdb_client.get_movie_metadata(tmdb_id)
    metadata = await crud.cache_movie_metadata(
        session,
        tmdb_id,
        directors=payload.get("directors", []),
        top_cast=payload.get("top_cast", []),
        keywords=payload.get("keywords", []),
    )
    return _movie_signals_from_metadata(metadata)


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

    cheap_scoring_started_at = time.perf_counter()
    for movie in candidates:
        components = _cheap_score_components(
            movie=movie,
            genre_scores_by_id=genre_scores_by_id,
            max_popularity=max_popularity,
        )
        movie["score_components"] = components
        movie["score"] = _weighted_score(components)

    candidates.sort(key=lambda movie: float(movie.get("score") or 0), reverse=True)
    cheap_scoring_ms = (time.perf_counter() - cheap_scoring_started_at) * 1000
    metadata_candidates = candidates[:TOP_METADATA_CANDIDATES]
    tail_candidates = candidates[TOP_METADATA_CANDIDATES:]

    metadata_started_at = time.perf_counter()
    signals_by_tmdb_id, cache_hits, fetched_count = await _load_candidate_signals(
        session=session,
        tmdb_client=tmdb_client,
        candidates=metadata_candidates,
    )
    metadata_ms = (time.perf_counter() - metadata_started_at) * 1000
    logger.debug(
        "Recommendation timing stage=metadata duration_ms=%.2f candidates=%s "
        "cache_hits=%s fetched=%s concurrency=%s",
        metadata_ms,
        len(metadata_candidates),
        cache_hits,
        fetched_count,
        METADATA_CONCURRENCY_LIMIT,
    )

    full_scoring_started_at = time.perf_counter()
    for movie in metadata_candidates:
        tmdb_id = int(movie["tmdb_id"])
        components = _score_components(
            movie=movie,
            signals=signals_by_tmdb_id[tmdb_id],
            genre_scores_by_id=genre_scores_by_id,
            taste_profile=taste_profile,
            max_popularity=max_popularity,
        )
        movie["score_components"] = components
        movie["score"] = _weighted_score(components)

    metadata_candidates.sort(
        key=lambda movie: float(movie.get("score") or 0),
        reverse=True,
    )
    full_scoring_ms = (time.perf_counter() - full_scoring_started_at) * 1000
    logger.debug(
        "Recommendation timing stage=scoring duration_ms=%.2f cheap_ms=%.2f "
        "full_ms=%.2f candidates=%s full_candidates=%s",
        cheap_scoring_ms + full_scoring_ms,
        cheap_scoring_ms,
        full_scoring_ms,
        len(candidates),
        len(metadata_candidates),
    )
    return metadata_candidates + tail_candidates


async def _load_candidate_signals(
    session: AsyncSession,
    tmdb_client: TmdbClient,
    candidates: list[dict[str, Any]],
) -> tuple[dict[int, MovieSignals], int, int]:
    signals_by_tmdb_id: dict[int, MovieSignals] = {}
    missing_tmdb_ids: list[int] = []

    for movie in candidates:
        tmdb_id = int(movie["tmdb_id"])
        cached = await crud.get_movie_metadata(session, tmdb_id)
        if cached is None:
            missing_tmdb_ids.append(tmdb_id)
            continue
        signals_by_tmdb_id[tmdb_id] = _movie_signals_from_metadata(cached)

    semaphore = asyncio.Semaphore(METADATA_CONCURRENCY_LIMIT)
    fetched_payloads = await asyncio.gather(
        *(
            _fetch_candidate_metadata(
                tmdb_client=tmdb_client,
                tmdb_id=tmdb_id,
                semaphore=semaphore,
            )
            for tmdb_id in missing_tmdb_ids
        )
    )
    for tmdb_id, payload in zip(missing_tmdb_ids, fetched_payloads):
        metadata = await crud.cache_movie_metadata(
            session,
            tmdb_id,
            directors=payload.get("directors", []),
            top_cast=payload.get("top_cast", []),
            keywords=payload.get("keywords", []),
        )
        signals_by_tmdb_id[tmdb_id] = _movie_signals_from_metadata(metadata)

    return (
        signals_by_tmdb_id,
        len(candidates) - len(missing_tmdb_ids),
        len(missing_tmdb_ids),
    )


async def _fetch_candidate_metadata(
    tmdb_client: TmdbClient,
    tmdb_id: int,
    semaphore: asyncio.Semaphore,
) -> dict[str, list[int]]:
    return await tmdb_client.get_movie_metadata(
        tmdb_id,
        semaphore=semaphore,
    )


def _movie_signals_from_metadata(metadata: Any) -> MovieSignals:
    return MovieSignals(
        directors=tuple(_parse_id_list(metadata.directors)),
        actors=tuple(_parse_id_list(metadata.top_cast)),
        keywords=tuple(_parse_id_list(metadata.keywords)),
    )


def _cheap_score_components(
    movie: dict[str, Any],
    genre_scores_by_id: dict[int, int],
    max_popularity: float,
) -> dict[str, float]:
    return {
        "genre": _genre_score(movie.get("genre_ids", []), genre_scores_by_id),
        "person": 0.0,
        "keyword": 0.0,
        "quality": _quality_score(
            float(movie.get("vote_average") or 0),
            int(movie.get("vote_count") or 0),
        ),
        "popularity": _popularity_score(
            float(movie.get("popularity") or 0),
            max_popularity,
        ),
    }


def _weighted_score(components: dict[str, float]) -> float:
    return sum(
        (
            components["genre"] * GENRE_SCORE_WEIGHT,
            components["person"] * PERSON_SCORE_WEIGHT,
            components["keyword"] * KEYWORD_SCORE_WEIGHT,
            components["quality"] * QUALITY_SCORE_WEIGHT,
            components["popularity"] * POPULARITY_SCORE_WEIGHT,
        )
    )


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
        return year_from is None and year_to is None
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
