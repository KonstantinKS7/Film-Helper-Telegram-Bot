import asyncio
import logging

from aiogram import Bot, Dispatcher

from app.config import get_settings
from app.db.session import create_db
from app.handlers import admin, add_movie, help, menu, my_lists, onboarding, recommend
from app.middlewares.user_identity import UserIdentityMiddleware


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("app.services.recommender").setLevel(logging.DEBUG)
    settings = get_settings()

    await create_db()

    bot = Bot(token=settings.bot_token)
    dp = Dispatcher()
    user_identity_middleware = UserIdentityMiddleware()
    dp.message.outer_middleware(user_identity_middleware)
    dp.callback_query.outer_middleware(user_identity_middleware)
    dp.include_router(admin.router)
    dp.include_router(onboarding.router)
    dp.include_router(my_lists.router)
    dp.include_router(add_movie.router)
    dp.include_router(recommend.router)
    dp.include_router(menu.router)
    dp.include_router(help.router)

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
