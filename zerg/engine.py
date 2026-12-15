"""Crawl engine."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from zerg.evo import (
    SIGNALS_NAME,
    UnknownSpiderClass,
    append_signal,
    scan_spider_features,
    spider_runtime_features,
)
from zerg.http import Fetch
from zerg.log import zlog
from zerg.models import (
    REASON_CALLBACK,
    REASON_DOWNLOAD,
    REASON_ERRBACK,
    REASON_HTTP,
    REASON_PARSE,
    REASON_YIELD,
    Callback,
    DownloadError,
    Failure,
    Request,
    Response,
    Stats,
)
from zerg.pipeline import Pipeline
from zerg.rate import RateLimiter
from zerg.scheduler import Scheduler
from zerg.spider import Spider
from zerg.util import as_float, as_int, now_iso

_MISSING = object()
_SIGNAL_STATS = (
    "requests",
    "items",
    "errors",
    "filtered",
    "challenges",
    "duration_s",
    "by_reason",
    "error_rate",
    "healthy",
)


def _resolve_callback(
    spider: Spider, cb: Callback, cache: dict[str, Any] | None = None
) -> Callable[..., Any] | None:
    """Resolve callback name or callable, memoizing name lookups per crawl."""
    if callable(cb):
        return cb
    if isinstance(cb, str):
        if cache is None:
            return getattr(spider, cb, None)
        fn = cache.get(cb, _MISSING)
        if fn is _MISSING:
            fn = getattr(spider, cb, None)
            cache[cb] = fn
        return fn
    return None


def _build_fetcher(spider: Spider) -> Any:
    """Build Fetch from spider settings."""
    headers = dict(spider.headers or {})
    n = max(1, spider.concurrency)

    if spider.use_impersonate:
        from zerg.http import ImpersonateFetch

        return ImpersonateFetch(
            concurrency=n,
            timeout=spider.timeout,
            max_retries=spider.max_retries,
            impersonate=spider.impersonate,
            headers=headers,
            proxy=spider.proxy,
            max_response_bytes=spider.max_response_bytes,
        )

    return Fetch(
        concurrency=n,
        timeout=spider.timeout,
        max_retries=spider.max_retries,
        headers=headers,
        proxy=spider.proxy,
        max_response_bytes=spider.max_response_bytes,
    )


@runtime_checkable
class CrawlObserver(Protocol):
    """Optional crawl event sink for metrics, tracing, or progress reporting."""

    def on_start(self, spider: Spider) -> None: ...

    def on_response(self, response: Response) -> None: ...

    def on_failure(self, failure: Failure) -> None: ...

    def on_item(self, item: dict[str, Any]) -> None: ...

    def on_request(self, request: Request) -> None: ...

    def on_finish(self, spider: Spider, stats: dict[str, Any]) -> None: ...


def _call_observers(observers: Sequence[Any], method: str, *args: Any) -> None:
    if not observers:
        return
    for obs in observers:
        fn = getattr(obs, method, None)
        if fn is None:
            continue
        try:
            fn(*args)
        except Exception as e:
            name = type(obs).__name__
            zlog("engine", "observer %s.%s failed: %s", name, method, e)


class Engine:
    """Run one spider to completion."""

    def __init__(
        self,
        spider: Spider,
        *,
        pipelines: list[Any] | None = None,
        fetcher: Any | None = None,
        data_dir: str | Path | None = None,
        observers: Sequence[CrawlObserver] | None = None,
        on_finish: Callable[[Spider, dict[str, Any]], None] | None = None,
        evo: bool = False,
        evo_dir: str | Path | None = None,
    ):
        self.spider = spider
        self._pipeline = Pipeline(*(pipelines or []))
        self._fetcher = fetcher
        self._data_dir = Path(data_dir) if data_dir else None
        self._observers = list(observers or [])
        self._on_finish = on_finish
        self._evo = evo
        self._evo_dir = Path(evo_dir) if evo_dir else None

    async def run(self) -> dict[str, Any]:
        spider = self.spider
        spider.data_dir = self._data_dir or Path("data") / spider.name
        spider.data_dir.mkdir(parents=True, exist_ok=True)

        own_fetcher = self._fetcher is None
        fetcher = self._fetcher or _build_fetcher(spider)

        if own_fetcher:
            async with fetcher:
                return await self._crawl(spider, fetcher)
        return await self._crawl(spider, fetcher)

    async def _crawl(self, spider: Spider, fetcher: Any) -> dict[str, Any]:
        t0 = time.perf_counter()
        stats = Stats(spider=spider.name, data_dir=str(spider.data_dir))
        scheduler = Scheduler(
            allowed_domains=spider.allowed_domains,
            max_depth=spider.max_depth,
            max_pending=spider.max_pending_requests,
        )
        observers = self._observers
        self._item_keys: dict[str, int] = {}
        self._failure_samples: list[str] = []
        self._yield_requests = 0
        _call_observers(observers, "on_start", spider)

        rate = spider.requests_per_second
        if rate is None and spider.delay > 0:
            rate = 1.0 / spider.delay
        limiter = RateLimiter(rate, spider.burst)
        n_workers = max(1, spider.concurrency)
        challenge_set = set(spider.challenge_statuses or [])
        callbacks: dict[str, Any] = {}

        async def enqueue_seed(req: Request) -> None:
            if await scheduler.enqueue(req):
                _call_observers(observers, "on_request", req)

        def enqueue_child(req: Request) -> None:
            if scheduler.push(req):
                _call_observers(observers, "on_request", req)

        async def emit(result: Any, source: str) -> None:
            if isinstance(result, Request):
                if self._evo:
                    self._yield_requests += 1
                enqueue_child(result)
            elif isinstance(result, dict):
                if self._evo:
                    for key in result:
                        name = str(key)
                        self._item_keys[name] = self._item_keys.get(name, 0) + 1
                _call_observers(observers, "on_item", result)
                if await self._pipeline.process(result, spider) is not None:
                    stats.items += 1
            else:
                stats.errors += 1
                stats.bump(REASON_YIELD)
                zlog(
                    spider.name,
                    "ignore yield type %s from %s",
                    type(result).__name__,
                    source,
                )

        async def handle_yields(raw: Any, *, source: str) -> None:
            """Feed callback output: single value, iterable, or async iterator."""
            if raw is None:
                return
            if isinstance(raw, (Request, dict)):
                await emit(raw, source)
                return
            if hasattr(raw, "__anext__"):
                async for result in raw:
                    await emit(result, source)
                return
            if asyncio.iscoroutine(raw):
                raw = await raw
                if raw is None:
                    return
                if isinstance(raw, (Request, dict)):
                    await emit(raw, source)
                    return
            if isinstance(raw, Iterable) and not isinstance(raw, (str, bytes, dict)):
                for result in raw:
                    await emit(result, source)

        async def dispatch_failure(failure: Failure) -> None:
            stats.errors += 1
            stats.bump(failure.reason)
            if self._evo and len(self._failure_samples) < 3:
                self._failure_samples.append(str(failure))
            _call_observers(observers, "on_failure", failure)
            fn = _resolve_callback(spider, failure.request.errback, callbacks)
            if fn is None:
                fn = getattr(spider, "errback", None)
            if fn is None:
                zlog(spider.name, "fail %s", failure)
                return
            try:
                await handle_yields(fn(failure), source="errback")
            except Exception as exc:
                stats.errors += 1
                stats.bump(REASON_ERRBACK)
                zlog(spider.name, "errback error %s: %s", failure.url, exc)

        async def process_request(req: Request) -> None:
            try:
                req = spider.prepare_request(req)
                await limiter.acquire()
                stats.requests += 1
                try:
                    resp = await fetcher.fetch(req)
                except asyncio.CancelledError:
                    raise
                except DownloadError as exc:
                    stats.retries += exc.retries
                    if exc.kind == "timeout":
                        stats.timeouts += 1
                    await dispatch_failure(
                        Failure(
                            request=req,
                            reason=REASON_DOWNLOAD,
                            exception=exc,
                        )
                    )
                    return
                except Exception as exc:
                    error = DownloadError(req, kind="backend", cause=exc)
                    await dispatch_failure(
                        Failure(
                            request=req,
                            reason=REASON_DOWNLOAD,
                            exception=error,
                        )
                    )
                    return
                if resp is None:
                    await dispatch_failure(Failure(request=req, reason=REASON_DOWNLOAD))
                    return
                stats.retries += resp.retries
                stats.downloaded_bytes += resp.bytes_received
                status = str(resp.status)
                stats.status_counts[status] = stats.status_counts.get(status, 0) + 1
                _call_observers(observers, "on_response", resp)
                if resp.status >= 400:
                    if resp.status in challenge_set:
                        stats.challenges += 1
                        stats.bump("challenge")
                    else:
                        await dispatch_failure(
                            Failure(
                                request=req,
                                reason=REASON_HTTP,
                                status=resp.status,
                                response=resp,
                            )
                        )
                        return

                callback = _resolve_callback(spider, req.callback, callbacks)
                if callback is None:
                    await dispatch_failure(
                        Failure(
                            request=req,
                            reason=REASON_CALLBACK,
                            status=resp.status,
                            response=resp,
                            exception=AttributeError(
                                f"missing callback {req.callback!r}"
                            ),
                        )
                    )
                    return
                try:
                    source = (
                        req.callback
                        if isinstance(req.callback, str)
                        else getattr(req.callback, "__name__", "callback")
                    )
                    await handle_yields(callback(resp), source=str(source))
                except Exception as exc:
                    await dispatch_failure(
                        Failure(
                            request=req,
                            reason=REASON_PARSE,
                            status=resp.status,
                            response=resp,
                            exception=exc,
                        )
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                error = DownloadError(req, kind="backend", cause=exc)
                await dispatch_failure(
                    Failure(
                        request=req,
                        reason=REASON_DOWNLOAD,
                        exception=error,
                    )
                )

        async def worker() -> None:
            while True:
                req = await scheduler.pop()
                try:
                    await process_request(req)
                finally:
                    scheduler.task_done()

        pipeline_open = False
        workers: list[asyncio.Task[Any]] = []
        fatal: BaseException | None = None
        try:
            await self._pipeline.open(spider)
            pipeline_open = True
            workers = [asyncio.create_task(worker()) for _ in range(n_workers)]
            async for req in spider.start():
                await enqueue_seed(req)
            await scheduler.join()
        except BaseException as exc:
            fatal = exc
            raise
        finally:
            close_error: BaseException | None = None
            try:
                for task in workers:
                    task.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
                if pipeline_open:
                    await self._pipeline.close(spider)
            except BaseException as exc:
                close_error = exc
                if fatal is None:
                    fatal = exc
                else:
                    zlog(spider.name, "pipeline close failed: %s", exc)
            finally:
                if isinstance(fatal, Exception) and self._evo:
                    try:
                        out = self._finalize_stats(stats, scheduler, t0)
                    except Exception as exc:
                        zlog(spider.name, "stats finalize failed: %s", exc)
                    else:
                        try:
                            self._write_signal(out, exception=fatal)
                        except Exception as exc:
                            zlog(spider.name, "signal write failed: %s", exc)
            if close_error is not None and fatal is close_error:
                raise close_error

        out = self._finalize_stats(stats, scheduler, t0)

        _call_observers(observers, "on_finish", spider, out)
        if self._on_finish is not None:
            try:
                self._on_finish(spider, out)
            except Exception as e:
                zlog(spider.name, "on_finish failed: %s", e)
        if self._evo:
            self._write_signal(out)
        return out

    def _finalize_stats(
        self, stats: Stats, scheduler: Scheduler, t0: float
    ) -> dict[str, Any]:
        """Fill derived counters and return the public stats dict."""
        spider = self.spider
        stats.filtered = scheduler.filtered
        stats.queue_peak = scheduler.queue_peak
        stats.queue_rejected = scheduler.rejected
        stats.duration_s = round(time.perf_counter() - t0, 3)
        out = stats.as_dict()
        req_n = as_int(out.get("requests"))
        err_n = as_int(out.get("errors"))
        err_rate = (err_n / req_n) if req_n else 0.0
        out["error_rate"] = round(err_rate, 4)
        threshold = getattr(spider, "health_error_rate", 0.5)
        if threshold is None:
            out["healthy"] = True
        else:
            limit = as_float(threshold, 0.5)
            out["healthy"] = (
                err_rate <= limit
                and as_int(out.get("queue_rejected")) == 0
                and (
                    as_int(out.get("items")) > 0
                    or as_int(out.get("challenges")) > 0
                    or req_n == 0
                )
            )
        return out

    def _write_signal(
        self, out: dict[str, Any], *, exception: Exception | None = None
    ) -> None:
        """Append one evo signal line for this crawl (success or fatal)."""
        stats = {key: out.get(key) for key in _SIGNAL_STATS}
        requests = as_int(out.get("requests"))
        items = as_int(out.get("items"))
        stats["items_per_req"] = round(items / requests, 2) if requests else 0.0
        signal = {
            "ts": now_iso(),
            "spider": self.spider.name,
            "tags": list(self.spider.tags or []),
            "features": self._features(),
            "keep": "experience",
            "stats": stats,
            "by_status": out.get("status_counts") or {},
            "by_host": {},
            "item_keys": dict(sorted(self._item_keys.items())),
            "failure_samples": list(self._failure_samples[:3]),
            "yield_requests": self._yield_requests,
            "exception": (
                f"{type(exception).__name__}: {exception}"
                if exception is not None
                else None
            ),
        }
        directory = self._evo_dir or Path("data/evo")
        append_signal(directory / SIGNALS_NAME, signal)

    def _features(self) -> list[str]:
        """Features from the spider's own source plus its class attributes."""
        features = set(spider_runtime_features(self.spider))
        try:
            source = inspect.getsourcefile(type(self.spider))
        except (TypeError, OSError):
            source = None
        if source:
            try:
                features.update(
                    scan_spider_features(source, class_name=type(self.spider).__name__)
                )
            except (OSError, UnicodeDecodeError, UnknownSpiderClass) as exc:
                zlog(self.spider.name, "feature scan skipped: %s", exc)
        return sorted(features)


async def crawl(
    spider: Spider | type[Spider],
    *,
    pipelines: list[Any] | None = None,
    fetcher: Any | None = None,
    data_dir: str | Path | None = None,
    observers: Sequence[CrawlObserver] | None = None,
    on_finish: Callable[[Spider, dict[str, Any]], None] | None = None,
    evo: bool = False,
    evo_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Run a spider and return crawl statistics."""
    if isinstance(spider, type):
        spider = spider()
    engine = Engine(
        spider,
        pipelines=pipelines,
        fetcher=fetcher,
        data_dir=data_dir,
        observers=observers,
        on_finish=on_finish,
        evo=evo,
        evo_dir=evo_dir,
    )
    return await engine.run()


async def crawl_many(
    spiders: Sequence[Spider | type[Spider]],
    *,
    pipelines_factory: Any | None = None,
    pipelines: list[Any] | None = None,
    fetcher_factory: Callable[[Spider], Any] | None = None,
    data_dir: str | Path | None = None,
    max_spiders: int = 3,
    observers_factory: Callable[[Spider], Iterable[CrawlObserver]] | None = None,
    observers: Sequence[CrawlObserver] | None = None,
    evo: bool = False,
    evo_dir: str | Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Run spiders with bounded parallelism and isolated failures."""
    sem = asyncio.Semaphore(max(1, max_spiders))
    results: dict[str, dict[str, Any]] = {}

    async def _one(spec: Spider | type[Spider]) -> None:
        spider = spec() if isinstance(spec, type) else spec
        name = spider.name
        async with sem:
            try:
                if pipelines_factory is not None:
                    pipes = list(pipelines_factory())
                elif pipelines is not None:
                    pipes = list(pipelines)
                else:
                    pipes = []
                if observers_factory is not None:
                    obs = list(observers_factory(spider))
                elif observers is not None:
                    obs = list(observers)
                else:
                    obs = []
                dd = Path(data_dir) / name if data_dir else None
                if fetcher_factory is None:
                    st = await crawl(
                        spider,
                        pipelines=pipes,
                        data_dir=dd,
                        observers=obs,
                        evo=evo,
                        evo_dir=evo_dir,
                    )
                else:
                    fetcher = fetcher_factory(spider)
                    async with fetcher:
                        st = await crawl(
                            spider,
                            pipelines=pipes,
                            fetcher=fetcher,
                            data_dir=dd,
                            observers=obs,
                            evo=evo,
                            evo_dir=evo_dir,
                        )
                results[name] = st
            except Exception as e:
                results[name] = Stats(spider=name, errors=1).as_dict() | {
                    "exception": repr(e)
                }

    await asyncio.gather(*[_one(s) for s in spiders])
    return results
