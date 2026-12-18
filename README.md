# datasette-desearch

Run a Desearch web query from the Datasette CLI and save the ranked results to a new SQLite database.

## Install

Use Python 3.12 or newer with Datasette 0.65.6 and pip in the same environment.

```sh
datasette install 'datasette-desearch==0.1.0'
datasette plugins
datasette desearch --help
```

## Search and explore

Create an API key in Desearch Console and set it as the `DESEARCH_API_KEY` environment variable through your shell or secret manager. If the variable is unset, the command asks for the key with input hidden in an interactive terminal. [Desearch API key guide](https://www.desearch.ai/docs/guide/introduction/api-keys?utm_source=datasette&utm_medium=referral)

```sh
datasette desearch "SQLite write-ahead logging documentation" --output results.db
datasette serve -i results.db --host 127.0.0.1
```

Open the local URL printed by Datasette, select the `results` database and then the `results` table. Sort by `rank` ascending to see the original Desearch order. The table includes the title, source URL and matching passages. `highlights` contains a JSON array of passages or SQL `NULL` when the API omits the field or returns null. A search with zero results creates an empty table.

Use a new output path on a filesystem that supports hard links. The command preserves existing files if the specified path already exists.

## Data and metering

Each invocation sends one HTTPS POST to the Desearch Search API with your query, a requested count of 10, and highlights enabled. The key goes in the Authorization header. The command saves only ranked results and has no automatic retries. Opening the database in Datasette reads local data. Desearch meters Search API usage separately. [Search API documentation](https://www.desearch.ai/docs/api-reference/post-search?utm_source=datasette&utm_medium=referral) · [Desearch pricing](https://www.desearch.ai/pricing?utm_source=datasette&utm_medium=referral)

Generated databases contain returned URLs and passages. Review their contents before sharing a database or serving it on a network.

## Remove

```sh
datasette uninstall --yes datasette-desearch
```

Uninstalling leaves generated databases in place. Archive them or delete them separately when you no longer need them.

For plugin and API support, contact support@desearch.ai. Include the plugin version, Datasette version and error text. Keep your API key private. [Desearch support](https://www.desearch.ai/contact?utm_source=datasette&utm_medium=referral)
