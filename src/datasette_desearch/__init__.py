import asyncio
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import aiohttp
import click
from datasette import hookimpl

SEARCH_URL = "https://api.desearch.ai/search"
RESULT_COUNT = 10
TIMEOUT = aiohttp.ClientTimeout(total=30, sock_connect=5, ceil_threshold=60)
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
INVALID_RESPONSE = "Desearch returned an invalid search response."


@hookimpl
def register_commands(cli):
    cli.add_command(desearch)


@click.command()
@click.argument("query")
@click.option(
    "--output",
    "-o",
    required=True,
    type=click.Path(path_type=Path),
    help="Path to a new SQLite database.",
)
def desearch(query, output):
    """Search the web with Desearch and save ranked results to SQLite."""
    query = query.strip()
    if not query:
        raise click.BadArgumentUsage("Provide a nonblank search query.")
    if len(query) > 2000:
        raise click.BadArgumentUsage(
            "The search query must be at most 2,000 characters."
        )
    if os.path.lexists(output):
        raise click.ClickException("The output already exists. Choose a new path.")

    key = os.environ.get("DESEARCH_API_KEY")
    if key is None and sys.stdin.isatty():
        key = click.prompt("Desearch API key", hide_input=True)
    if not key:
        raise click.ClickException(
            "Set DESEARCH_API_KEY or run in an interactive terminal."
        )
    if not all("!" <= character <= "~" for character in key):
        raise click.ClickException("DESEARCH_API_KEY contains invalid characters.")

    try:
        # Stage beside the destination so the final hard link stays on one filesystem.
        with TemporaryDirectory(
            prefix=".datasette-desearch-", dir=output.parent
        ) as directory:
            staged = Path(directory) / "results.db"
            staged.touch(mode=0o600, exist_ok=False)
            rows = asyncio.run(search(query, key))
            write_database(staged, rows)
            try:
                os.link(staged, output)
            except FileExistsError:
                raise click.ClickException(
                    "The output already exists. Choose a new path."
                ) from None
    except (OSError, sqlite3.Error):
        raise click.ClickException(
            "Could not write the SQLite database. Choose a writable directory that supports hard links."
        ) from None

    click.echo(f"Saved {len(rows)} result(s) to a new SQLite database.")


async def search(query, key):
    headers = {"Authorization": key, "User-Agent": "datasette-desearch/0.1.0"}
    request = {"query": query, "count": RESULT_COUNT, "highlights": True}
    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT, trust_env=False) as client:
            async with client.post(
                SEARCH_URL, headers=headers, json=request, allow_redirects=False
            ) as response:
                if response.status in (401, 403):
                    raise click.ClickException(
                        "Desearch refused access. Check your API key."
                    )
                if response.status == 429:
                    raise click.ClickException(
                        "Desearch rate-limited the search. Try again later."
                    )
                if response.status != 200:
                    raise click.ClickException(
                        f"Desearch search failed (HTTP {response.status})."
                    )

                body = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise click.ClickException(
                            "The Desearch response exceeded the size limit."
                        )
                    body.extend(chunk)
    except TimeoutError:
        raise click.ClickException("The Desearch search timed out.") from None
    except aiohttp.ClientError:
        raise click.ClickException(
            "Could not reach Desearch or read the response."
        ) from None

    try:
        return result_rows(json.loads(body), key)
    except (ValueError, RecursionError):
        raise click.ClickException(INVALID_RESPONSE) from None


def result_rows(payload, key):
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list) or len(results) > RESULT_COUNT:
        raise ValueError

    rows = []
    for rank, result in enumerate(results, start=1):
        if not isinstance(result, dict):
            raise ValueError
        url = result.get("url")
        title = result.get("title")
        highlights = result.get("highlights")
        if not isinstance(url, str) or not isinstance(title, str):
            raise ValueError
        if highlights is not None and (
            not isinstance(highlights, list)
            or any(not isinstance(passage, str) for passage in highlights)
        ):
            raise ValueError

        if "\\" in url or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
            raise ValueError
        address = urlsplit(url)
        if (
            address.scheme not in ("http", "https")
            or not address.hostname
            or address.username is not None
            or address.port == 0
        ):
            raise ValueError

        for text in (url, title, *(highlights or [])):
            text.encode("utf-8")
            if key in text:
                raise ValueError

        passages = (
            None if highlights is None else json.dumps(highlights, ensure_ascii=False)
        )
        rows.append((rank, title, url, passages))
    return rows


def write_database(path, rows):
    with closing(sqlite3.connect(path)) as database, database:
        database.execute(
            """
            CREATE TABLE results (
                rank INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                highlights TEXT
            )
            """
        )
        database.executemany(
            "INSERT INTO results (rank, title, url, highlights) VALUES (?, ?, ?, ?)",
            rows,
        )
