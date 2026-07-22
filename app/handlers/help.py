from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message


router = Router(name="help")


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await send_help_message(message)


async def send_help_message(message: Message) -> None:
    await message.answer(
        "🎬 FilmHelper — краткая справка\n\n"
        "Перед подборкой можно выбрать разовый жанр и пресет годов. Затем "
        "рекомендации открываются каруселью в одном сообщении: ◀/▶ листают "
        "готовую подборку, 📌 и 👎 сохраняют выбор и сразу показывают следующий "
        "фильм, ✅ просит оценку 0–10. При возврате обработанный фильм показывает "
        "актуальный статус и кнопку «↩️ Отменить». «🔄 Новая подборка» заново "
        "собирает пул с тем же разовым жанром.\n\n"
        "В списках нажми номер фильма, чтобы открыть карточку. После удаления, "
        "оценки или возврата бот сам покажет обновлённую страницу списка.\n\n"
        "/recommend — открыть карусель рекомендаций\n"
        "/recommend_filters — настроить годы\n"
        "/reset_year_filter — сбросить фильтр годов\n"
        "/add — добавить просмотренный фильм\n"
        "/my_movies — просмотренные и оценки\n"
        "/planned — фильмы в планах\n"
        "/disliked — фильмы, скрытые из рекомендаций\n"
        "/my_taste — жанровый профиль и точная настройка вкусов\n"
        "/excluded_genres — чёрный список жанров\n"
        "/retake_survey — заново оценить жанры\n"
        "/help — эта справка"
    )
