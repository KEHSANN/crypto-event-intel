import asyncio

from app.sources.parallel_search import ParallelSearchSource


async def main():
    src = ParallelSearchSource()

    try:
        count = 0

        async for news in src.fetch():
            count += 1

            print("\n" + "=" * 80)
            print("RAW NEWS #", count)
            print("=" * 80)
            print("SOURCE:", news.source)
            print("TITLE :", news.title)
            print("URL   :", news.url)
            print("DATE  :", news.published_at)
            print("CONTENT:")
            print(news.content[:500])

        print("\nTOTAL:", count)

    finally:
        await src.close()


if __name__ == "__main__":
    asyncio.run(main())
