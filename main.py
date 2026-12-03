"""Точка входа: в одном процессе работают веб-сервер (FastAPI) и Telegram-бот (aiogram) с общей базой."""
import asyncio, os, logging
import uvicorn
from bot import main as bot_main  # bot импортирует core: загрузка Token.env и миграция базы

async def run_bot_safely():
    try: await bot_main()
    except Exception: logging.exception('Telegram-бот остановлен; сайт продолжает работать')

async def main():
    config = uvicorn.Config('server:app', host=os.getenv('HOST', '0.0.0.0'), port=int(os.getenv('PORT', '3000')),
                            log_level='info', proxy_headers=True, forwarded_allow_ips='*')
    server = uvicorn.Server(config)
    bot_task = asyncio.create_task(run_bot_safely())
    try: await server.serve()
    finally:
        bot_task.cancel(); await asyncio.gather(bot_task, return_exceptions=True)

if __name__ == '__main__': asyncio.run(main())
