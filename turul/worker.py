"""Bounded jobs. Only the current user's provider grants leave this process."""

import asyncio
import logging
import time
from uuid import uuid4

from turul.config import Denied, settings
from turul.context import observations, resolve, source_digest
from turul.privacy import Aliases
from turul.review import observer, review
from turul.store import Store


async def run_one(store, load=settings):
    job = store.claim()
    if not job:
        return False

    def authorize():
        config, access = load()
        if config.revision != job["config"] or (job["expires"] and time.time() >= job["expires"]):
            raise Denied
        return config, access.authorize_owner(job["owner"], config, job["profile"])

    try:
        from turul.intelligence import analyze

        async with asyncio.timeout(1700):
            config, grant = authorize()
            before, after, revisions, facts = await resolve(config, grant, job)
            graph = await asyncio.to_thread(analyze, before, after)
            aliases = Aliases()

            async def recheck():
                if authorize()[1] != grant:
                    raise Denied
                pinned = {**job, "result": {"revisions": revisions}}
                old, new, _, _ = await resolve(config, grant, pinned)
                if old != before or new != after or authorize()[1] != grant:
                    raise Denied

            async def invoke(name, candidates, phase):
                from turul.inference import assess

                await recheck()
                model = config.models[name]
                return await assess(
                    model.provider,
                    model.model,
                    grant.models[name].get_secret_value(),
                    graph["changes"],
                    candidates,
                    phase,
                    observer(store, job, phase),
                    aliases,
                )

            result = await review(graph, config.profiles[job["profile"]], invoke)
            await recheck()
            result.update(
                revisions=revisions,
                context_counts={k: len(v) for k, v in facts.items()},
                observations=observations(facts, revisions["head"]),
            )
            store.finish(job, graph, result, source_digest(before, after))
    except Denied:
        store.fail(job, "authorization expired or changed")
    except Exception:  # noqa: BLE001 - isolate malformed inputs without logging sensitive data
        logging.getLogger(__name__).error("Review failed: %s", job["id"])
        store.fail(job, "review failed")
    return True


async def presence(store):
    worker = uuid4().hex
    while True:
        config, _ = settings()
        await asyncio.to_thread(store.heartbeat, worker, config.revision)
        await asyncio.sleep(10)


async def main():
    settings()
    store = Store.connect()
    store.initialize()
    try:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(presence(store))
            while True:
                if not await run_one(store):
                    await asyncio.sleep(1)
    finally:
        store.mongo.close()


if __name__ == "__main__":
    asyncio.run(main())
