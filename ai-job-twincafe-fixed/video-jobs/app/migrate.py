import asyncio

from app import repo
from app.config import Settings

if __name__ == "__main__":
    asyncio.run(repo.migrate(Settings().database_url))
