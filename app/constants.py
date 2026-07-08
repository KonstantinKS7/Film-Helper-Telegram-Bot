GENRE_ID_BY_NAME: dict[str, int] = {
    "детектив": 9648,
    "комедия": 35,
    "драма": 18,
    "ужасы": 27,
    "фантастика": 878,
    "триллер": 53,
    "боевик": 28,
    "мелодрама": 10749,
    "аниме": 16,
    "документалка": 99,
    "фэнтези": 14,
    "приключения": 12,
}

GENRE_NAME_BY_ID: dict[int, str] = {
    genre_id: genre_name for genre_name, genre_id in GENRE_ID_BY_NAME.items()
}

ONBOARDING_GENRES: tuple[str, ...] = tuple(GENRE_ID_BY_NAME.keys())


def normalize_genre_name(genre: str) -> str:
    if genre in GENRE_ID_BY_NAME:
        return genre

    # Старые версии файлов сохраняли кириллицу как mojibake. Восстанавливаем такие значения,
    # чтобы существующие профили пользователей продолжили работать после исправления кодировки.
    try:
        restored = genre.encode("cp1251").decode("utf-8")
    except UnicodeError:
        return genre
    return restored if restored in GENRE_ID_BY_NAME else genre


def get_genre_id(genre: str) -> int | None:
    return GENRE_ID_BY_NAME.get(normalize_genre_name(genre))
