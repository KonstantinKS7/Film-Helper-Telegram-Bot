from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message


router = Router(name="help")


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await send_help_message(message)


async def send_help_message(message: Message) -> None:
    await message.answer(
        "🎬 Команды FilmHelper\n\n"
        "/start — начать заново / пройти опрос предпочтений\n"
        "/retake_survey — перепройти опрос по жанрам\n"
        "/my_taste — посмотреть свой текущий жанровый профиль\n"
        "/excluded_genres — настроить чёрный список жанров\n"
        "/add — добавить просмотренный фильм и поставить оценку\n"
        "/my_movies — список просмотренных фильмов с оценками\n"
        "/recommend — получить рекомендации фильмов\n"
        "/recommend_filters — настроить фильтр рекомендаций по годам\n"
        "/reset_year_filter — сбросить фильтр по годам\n"
        "/planned — список фильмов, отмеченных «В планы»\n"
        "/disliked — список фильмов, отмеченных «Не хочу смотреть»\n"
        "/help — это сообщение"
    )
