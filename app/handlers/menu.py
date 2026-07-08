from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.handlers.add_movie import ask_movie_title
from app.handlers.help import send_help_message
from app.handlers.my_lists import send_movie_list
from app.handlers.onboarding import show_my_taste
from app.handlers.recommend import start_recommend_flow
from app.keyboards.menu import (
    ADD_MOVIE_BUTTON,
    DISLIKED_BUTTON,
    HELP_BUTTON,
    MY_MOVIES_BUTTON,
    MY_TASTE_BUTTON,
    PLANNED_BUTTON,
    RECOMMEND_BUTTON,
)


router = Router(name="menu")


@router.message(F.text == RECOMMEND_BUTTON)
async def menu_recommend(message: Message) -> None:
    await start_recommend_flow(message)


@router.message(F.text == ADD_MOVIE_BUTTON)
async def menu_add_movie(message: Message, state: FSMContext) -> None:
    await ask_movie_title(message, state)


@router.message(F.text == MY_MOVIES_BUTTON)
async def menu_my_movies(message: Message) -> None:
    await send_movie_list(message, "watched", page=0)


@router.message(F.text == PLANNED_BUTTON)
async def menu_planned(message: Message) -> None:
    await send_movie_list(message, "planned", page=0)


@router.message(F.text == DISLIKED_BUTTON)
async def menu_disliked(message: Message) -> None:
    await send_movie_list(message, "disliked", page=0)


@router.message(F.text == MY_TASTE_BUTTON)
async def menu_my_taste(message: Message) -> None:
    await show_my_taste(message)


@router.message(F.text == HELP_BUTTON)
async def menu_help(message: Message) -> None:
    await send_help_message(message)
